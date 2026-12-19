"""双估值、快速变现与组合聚合。纯函数，无 I/O。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, TypedDict

PLATFORM_KEYS = ("buff", "youshu", "c5", "haloskins")
DISPLAY_NAMES = {
    "buff": "BUFF",
    "youshu": "悠悠有品",
    "c5": "C5",
    "haloskins": "HALOSKINS",
    "steam": "Steam",
}

_PLATFORM_ALIASES = {
    "buff": "buff",
    "youshu": "youshu",
    "youpin": "youshu",
    "c5": "c5",
    "haloskins": "haloskins",
    "steam": "steam",
}


class PlatformQuoteUsed(TypedDict):
    platform: str
    raw_platform: str
    sell_price_cents: int | None
    bid_price_cents: int | None
    sell_count: int | None
    bid_count: int | None
    currency: str
    update_time: str | None
    fetched_at: str | None
    included_in_median: bool
    exclusion_reasons: list[str]


class Valuation(TypedDict):
    market_hash_name: str
    quantity: int
    median_sell_price_cents: int | None
    median_market_value_cents: int | None
    coverage: str
    platform_quotes: list[PlatformQuoteUsed]
    steam_sell_price_cents: int | None
    quick_sale_per_item_cents: int | None
    quick_sale_bid_source: str | None
    quick_sale_gross_per_item_cents: int | None
    fee_known: bool
    depth_known: bool
    quick_sale_total_cents: int | None
    quick_sale_known_quantity: int
    restricted_quantity: int
    unknown_price_quantity: int
    quick_sale_coverage: float
    reasons: list[str]
    stale: bool
    as_of: str


def parse_iso(value: str | None) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def normalize_platform(raw: Any) -> tuple[str, str]:
    raw_text = "" if raw is None else str(raw)
    key = raw_text.strip().lower()
    mapped = _PLATFORM_ALIASES.get(key, key)
    return mapped, raw_text


def yuan_to_cents(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    cents = (amount * Decimal(100)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(cents)


def _as_cents(quote: dict, yuan_key: str, cents_key: str) -> int | None:
    if quote.get(cents_key) is not None:
        try:
            return int(quote[cents_key])
        except (TypeError, ValueError):
            return None
    return yuan_to_cents(quote.get(yuan_key))


def _round_cents(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def median_cents(values: list[int]) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return int(ordered[mid])
    avg = (Decimal(ordered[mid - 1]) + Decimal(ordered[mid])) / Decimal(2)
    return _round_cents(avg)


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _quote_time(quote: dict) -> datetime | None:
    times = [parse_iso(quote.get("fetched_at")), parse_iso(quote.get("update_time"))]
    present = [t for t in times if t is not None]
    if not present:
        return None
    return max(present)


def _is_stale(quote: dict, now_dt: datetime, stale_after_hours: float) -> tuple[bool, str | None]:
    qt = _quote_time(quote)
    if qt is None:
        return True, "missing_time"
    age = now_dt - qt
    if age > timedelta(hours=float(stale_after_hours)):
        return True, "stale"
    return False, None


def _currency_ok(quote: dict) -> bool:
    currency = str(quote.get("currency") or "UNKNOWN").strip().upper()
    return currency == "CNY"


def _fee_rate(fee_rates: dict | None, platform: str) -> Decimal | None:
    if not fee_rates or platform not in fee_rates:
        return None
    raw = fee_rates[platform]
    if raw is None:
        return None
    try:
        rate = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None
    if rate < 0:
        return None
    return rate


def _restricted_quantity(
    quantity: int,
    tradable: bool | None,
    locked_until: str | None,
    now_dt: datetime,
) -> int:
    if tradable is not True:
        return quantity
    if locked_until:
        lock_dt = parse_iso(locked_until)
        if lock_dt is None or lock_dt > now_dt:
            return quantity
    return 0


def estimate_valuation(
    quotes: list[dict],
    *,
    quantity: int,
    now: str,
    stale_after_hours: float = 24.0,
    fee_rates: dict[str, str | float] | None = None,
    platform_fees: dict[str, str] | None = None,
    tradable: bool | None = True,
    locked_until: str | None = None,
    target_price_cents: int | None = None,
    max_outlier_ratio: float = 10.0,
) -> Valuation:
    del target_price_cents  # 估值不依赖目标价，保留签名供主控传入
    now_dt = parse_iso(now)
    if now_dt is None:
        raise ValueError("now must be an ISO-8601 timestamp")
    fees = fee_rates if fee_rates is not None else platform_fees
    qty = int(quantity)
    reasons: list[str] = []
    platform_quotes: list[PlatformQuoteUsed] = []
    steam_sell: int | None = None
    steam_seen = False

    prepared: list[dict] = []
    for raw in quotes or []:
        quote = dict(raw)
        platform, raw_platform = normalize_platform(quote.get("platform") or quote.get("raw_platform"))
        if quote.get("raw_platform"):
            raw_platform = str(quote.get("raw_platform"))
        sell_cents = _as_cents(quote, "sell_price", "sell_price_cents")
        bid_cents = _as_cents(quote, "bid_price", "bid_price_cents")
        currency = str(quote.get("currency") or "UNKNOWN").strip().upper() or "UNKNOWN"
        stale, stale_reason = _is_stale(quote, now_dt, stale_after_hours)
        prepared.append(
            {
                "quote": quote,
                "platform": platform,
                "raw_platform": raw_platform,
                "sell_cents": sell_cents,
                "bid_cents": bid_cents,
                "currency": currency,
                "stale": stale,
                "stale_reason": stale_reason,
                "sell_count": quote.get("sell_count"),
                "bid_count": quote.get("bid_count"),
                "update_time": quote.get("update_time"),
                "fetched_at": quote.get("fetched_at"),
            }
        )

    candidates: list[dict] = []
    for item in prepared:
        excl: list[str] = []
        platform = item["platform"]
        if platform == "steam":
            steam_seen = True
            if item["sell_cents"] is not None and item["sell_cents"] > 0 and item["currency"] == "CNY":
                steam_sell = item["sell_cents"]
            if item["stale"]:
                reasons.append("steam_stale")
                if item["stale_reason"]:
                    excl.append(item["stale_reason"])
            excl.append("steam_reference_only")
            platform_quotes.append(
                {
                    "platform": platform,
                    "raw_platform": item["raw_platform"],
                    "sell_price_cents": item["sell_cents"],
                    "bid_price_cents": item["bid_cents"],
                    "sell_count": item["sell_count"],
                    "bid_count": item["bid_count"],
                    "currency": item["currency"],
                    "update_time": item["update_time"],
                    "fetched_at": item["fetched_at"],
                    "included_in_median": False,
                    "exclusion_reasons": _dedupe(excl),
                }
            )
            continue

        if item["currency"] != "CNY":
            excl.append("currency_not_cny")
        if platform not in PLATFORM_KEYS:
            excl.append("platform_not_in_scope")
        if item["sell_cents"] is None:
            excl.append("no_sell_price")
        elif item["sell_cents"] <= 0:
            excl.append("non_positive")
        if item["stale"]:
            excl.append(item["stale_reason"] or "stale")

        usable = (
            not excl
            and platform in PLATFORM_KEYS
            and item["currency"] == "CNY"
            and item["sell_cents"] is not None
            and item["sell_cents"] > 0
            and not item["stale"]
        )
        item["exclusion_reasons"] = excl
        item["usable_pre_outlier"] = usable
        if usable:
            candidates.append(item)
        else:
            reasons.extend(excl)
            platform_quotes.append(
                {
                    "platform": platform,
                    "raw_platform": item["raw_platform"],
                    "sell_price_cents": item["sell_cents"],
                    "bid_price_cents": item["bid_cents"],
                    "sell_count": item["sell_count"],
                    "bid_count": item["bid_count"],
                    "currency": item["currency"],
                    "update_time": item["update_time"],
                    "fetched_at": item["fetched_at"],
                    "included_in_median": False,
                    "exclusion_reasons": _dedupe(excl),
                }
            )

    if len(candidates) >= 2:
        cand_median = median_cents([c["sell_cents"] for c in candidates])
        ratio = Decimal(str(max_outlier_ratio))
        kept: list[dict] = []
        if cand_median and cand_median > 0:
            high = Decimal(cand_median) * ratio
            low = Decimal(cand_median) / ratio
            for cand in candidates:
                price = Decimal(cand["sell_cents"])
                if price > high or price < low:
                    cand["exclusion_reasons"] = ["outlier"]
                    reasons.append("outlier")
                    platform_quotes.append(
                        {
                            "platform": cand["platform"],
                            "raw_platform": cand["raw_platform"],
                            "sell_price_cents": cand["sell_cents"],
                            "bid_price_cents": cand["bid_cents"],
                            "sell_count": cand["sell_count"],
                            "bid_count": cand["bid_count"],
                            "currency": cand["currency"],
                            "update_time": cand["update_time"],
                            "fetched_at": cand["fetched_at"],
                            "included_in_median": False,
                            "exclusion_reasons": ["outlier"],
                        }
                    )
                else:
                    kept.append(cand)
            candidates = kept

    included_prices: list[int] = []
    for cand in candidates:
        included_prices.append(cand["sell_cents"])
        platform_quotes.append(
            {
                "platform": cand["platform"],
                "raw_platform": cand["raw_platform"],
                "sell_price_cents": cand["sell_cents"],
                "bid_price_cents": cand["bid_cents"],
                "sell_count": cand["sell_count"],
                "bid_count": cand["bid_count"],
                "currency": cand["currency"],
                "update_time": cand["update_time"],
                "fetched_at": cand["fetched_at"],
                "included_in_median": True,
                "exclusion_reasons": [],
            }
        )

    median = median_cents(included_prices)
    n_src = len(included_prices)
    if n_src == 0:
        coverage = "none"
    elif n_src == 1:
        coverage = "single"
    else:
        coverage = "multi"
    market_value = None if median is None else median * qty
    unknown_price_quantity = qty if median is None else 0

    restricted = _restricted_quantity(qty, tradable, locked_until, now_dt)
    unrestricted = max(0, qty - restricted)

    bid_candidates: list[dict] = []
    for item in prepared:
        if item["platform"] not in PLATFORM_KEYS:
            continue
        if item["currency"] != "CNY":
            continue
        if item["bid_cents"] is None or item["bid_cents"] <= 0:
            continue
        if item["stale"]:
            continue
        bid_candidates.append(item)

    fee_known = False
    depth_known = False
    quick_per: int | None = None
    quick_gross: int | None = None
    quick_source: str | None = None
    quick_total: int | None = None
    quick_known_qty = 0

    if bid_candidates:
        best = max(bid_candidates, key=lambda x: (x["bid_cents"], x["platform"]))
        quick_source = best["platform"]
        quick_gross = int(best["bid_cents"])
        rate = _fee_rate(fees, quick_source)
        if rate is None:
            fee_known = False
            quick_per = quick_gross
            reasons.append("fee_unknown")
        else:
            fee_known = True
            quick_per = _round_cents(Decimal(quick_gross) * (Decimal(1) - rate))
        bid_count = best["bid_count"]
        if bid_count is None:
            depth_known = False
            quick_total = None
            quick_known_qty = 0
            reasons.append("depth_unknown")
        else:
            depth_known = True
            try:
                depth = int(bid_count)
            except (TypeError, ValueError):
                depth = 0
                depth_known = False
                reasons.append("depth_unknown")
            if depth_known:
                quick_known_qty = max(0, min(unrestricted, depth))
                quick_total = quick_per * quick_known_qty
            else:
                quick_total = None
                quick_known_qty = 0
    else:
        if qty > 0:
            reasons.append("no_valid_bid")

    four_quotes = [p for p in prepared if p["platform"] in PLATFORM_KEYS]
    has_fresh_four = any((not p["stale"]) and p["currency"] == "CNY" for p in four_quotes)
    if not quotes:
        stale_flag = True
    elif not has_fresh_four:
        stale_flag = True
    elif median is None and bool(quotes):
        stale_flag = True
    else:
        stale_flag = False

    if steam_seen and steam_sell is None:
        reasons.append("steam_unpriced")

    name = ""
    for raw in quotes or []:
        if raw.get("market_hash_name"):
            name = str(raw["market_hash_name"])
            break

    coverage_ratio = 0.0 if qty <= 0 else (quick_known_qty / qty)
    return {
        "market_hash_name": name,
        "quantity": qty,
        "median_sell_price_cents": median,
        "median_market_value_cents": market_value,
        "coverage": coverage,
        "platform_quotes": platform_quotes,
        "steam_sell_price_cents": steam_sell,
        "quick_sale_per_item_cents": quick_per,
        "quick_sale_bid_source": quick_source,
        "quick_sale_gross_per_item_cents": quick_gross,
        "fee_known": fee_known,
        "depth_known": depth_known,
        "quick_sale_total_cents": quick_total,
        "quick_sale_known_quantity": quick_known_qty,
        "restricted_quantity": restricted,
        "unknown_price_quantity": unknown_price_quantity,
        "quick_sale_coverage": float(coverage_ratio),
        "reasons": _dedupe(reasons),
        "stale": stale_flag,
        "as_of": now,
    }


def valuation_portfolio(
    quotes_by_name: dict[str, list[dict]],
    holdings: list[dict],
    *,
    now: str,
    stale_after_hours: float = 24.0,
    fee_rates: dict[str, str | float] | None = None,
    target_prices: dict[str, int] | None = None,
) -> dict:
    grouped: dict[str, list[dict]] = {}
    for holding in holdings or []:
        name = str(holding.get("market_hash_name") or "")
        grouped.setdefault(name, []).append(holding)

    items: dict[str, Valuation] = {}
    reasons: list[str] = []
    priced_quantity = 0
    unpriced_quantity = 0
    single_source_quantity = 0
    total_qty = 0
    market_sum = 0
    any_priced = False
    quick_sum = 0
    any_quick = False
    quick_known = 0
    quick_restricted = 0
    steam_sum = 0
    any_steam = False

    now_dt = parse_iso(now)
    if now_dt is None:
        raise ValueError("now must be an ISO-8601 timestamp")

    for name, group in grouped.items():
        qty = sum(int(h.get("quantity") or 0) for h in group)
        total_qty += qty
        restricted = 0
        for h in group:
            restricted += _restricted_quantity(
                int(h.get("quantity") or 0),
                h.get("tradable", True),
                h.get("locked_until"),
                now_dt,
            )
        quotes = list((quotes_by_name or {}).get(name) or [])
        target = None if not target_prices else target_prices.get(name)
        val = estimate_valuation(
            quotes,
            quantity=qty,
            now=now,
            stale_after_hours=stale_after_hours,
            fee_rates=fee_rates,
            tradable=True,
            locked_until=None,
            target_price_cents=target,
        )
        val["market_hash_name"] = name
        val["restricted_quantity"] = restricted
        unrestricted = max(0, qty - restricted)
        if val["depth_known"] and val["quick_sale_per_item_cents"] is not None:
            original_known = val["quick_sale_known_quantity"]
            if original_known >= qty:
                new_known = unrestricted
            else:
                new_known = max(0, min(unrestricted, original_known))
            val["quick_sale_known_quantity"] = new_known
            val["quick_sale_total_cents"] = val["quick_sale_per_item_cents"] * new_known
        else:
            val["quick_sale_known_quantity"] = 0
            if not val["depth_known"]:
                val["quick_sale_total_cents"] = None
        val["quick_sale_coverage"] = 0.0 if qty <= 0 else val["quick_sale_known_quantity"] / qty
        items[name] = val
        reasons.extend(val["reasons"])

        if val["median_market_value_cents"] is None:
            unpriced_quantity += qty
        else:
            any_priced = True
            priced_quantity += qty
            market_sum += val["median_market_value_cents"]
            if val["coverage"] == "single":
                single_source_quantity += qty
        if val["quick_sale_total_cents"] is not None:
            any_quick = True
            quick_sum += val["quick_sale_total_cents"]
        quick_known += val["quick_sale_known_quantity"]
        quick_restricted += val["restricted_quantity"]
        if val["steam_sell_price_cents"] is not None:
            any_steam = True
            steam_sum += val["steam_sell_price_cents"] * qty

    coverage = 0.0 if total_qty <= 0 else priced_quantity / total_qty
    return {
        "items": items,
        "total_market_value_cents": market_sum if any_priced else None,
        "priced_quantity": priced_quantity,
        "unpriced_quantity": unpriced_quantity,
        "single_source_quantity": single_source_quantity,
        "total_quick_sale_cents": quick_sum if any_quick else None,
        "quick_sale_known_quantity": quick_known,
        "quick_sale_restricted_quantity": quick_restricted,
        "steam_reference_total_cents": steam_sum if any_steam else None,
        "coverage": float(coverage),
        "reasons": _dedupe(reasons),
    }
