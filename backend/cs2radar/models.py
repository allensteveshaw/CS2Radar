"""Shared data-model TypedDicts matching API_CONTRACT.md §2.6 (for typing & docs)."""
from __future__ import annotations

from typing import Any, Literal, TypedDict


class HoldingItem(TypedDict):
    item_id: str
    asset_id: str | None
    market_hash_name: str
    quantity: int
    tradable: bool | None
    locked_until: str | None
    acquired_date: str | None
    acquired_price_cents: int | None
    tracking_base_price_cents: int | None
    tracking_base_at: str | None
    local_only: bool
    needs_manual_match: bool
    notes: str | None
    updated_at: str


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


class SignalEvidence(TypedDict):
    signal_type: Literal[
        "low_percentile_reversal", "breakout_persistence", "relative_strength", "cross_platform_spread"
    ]
    direction: str
    subject: str
    holdings_relation: str
    trigger_text: str
    metrics: dict[str, Any]
    counter_evidence: list[str]
    sample_size: int
    source_times: dict[str, str | None]
    risks: list[str]
    invalidation: str
    next_review: str
    rule_version: str
    confidence: str
    degraded: bool
    degrade_reasons: list[str]
    as_of: str
