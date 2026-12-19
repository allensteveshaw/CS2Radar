"""Worker C 估值 / 损益 / 信号 / 回放测试。固定时钟，不联网。"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from cs2radar.analytics.backtest import ReplayClock, replay
from cs2radar.analytics.pnl import (
    RANGE_SECONDS,
    benchmark_series,
    business_date_of,
    compute_cost_and_tracking,
    compute_day_pnl,
)
from cs2radar.analytics.signals import (
    evaluate_item,
    merge_params,
    params_version,
    resolve_conflicts,
    signal_breakout,
    signal_cross_platform_spread,
    signal_low_percentile,
    signal_relative_strength,
)
from cs2radar.analytics.valuation import (
    DISPLAY_NAMES,
    PLATFORM_KEYS,
    estimate_valuation,
    valuation_portfolio,
    yuan_to_cents,
)

NOW = "2026-12-19T12:00:00Z"
NAME = "AK-47 | Case Hardened (Field-Tested)"


def _quote(
    platform: str,
    sell: str | None,
    *,
    bid: str | None = "90.00",
    bid_count: int | None = 5,
    currency: str = "CNY",
    fetched_at: str = NOW,
    update_time: str | None = None,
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
        "update_time": update_time or fetched_at,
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


def _all_text(signal: dict) -> str:
    chunks = [
        str(signal.get("trigger_text") or ""),
        str(signal.get("invalidation") or ""),
        str(signal.get("next_review") or ""),
        " ".join(signal.get("counter_evidence") or []),
        " ".join(signal.get("risks") or []),
        " ".join(signal.get("degrade_reasons") or []),
    ]
    return " ".join(chunks)


def test_platform_keys_and_display_names():
    assert PLATFORM_KEYS == ("buff", "youshu", "c5", "haloskins")
    assert DISPLAY_NAMES["youshu"] == "悠悠有品"
    assert DISPLAY_NAMES["steam"] == "Steam"


def test_median_single_source():
    val = estimate_valuation(
        [_quote("buff", "100.00")],
        quantity=2,
        now=NOW,
        fee_rates={"buff": "0.025"},
    )
    assert val["median_sell_price_cents"] == 10000
    assert val["median_market_value_cents"] == 20000
    assert val["coverage"] == "single"
    assert val["unknown_price_quantity"] == 0
    assert val["as_of"] == NOW


def test_median_multi_source_even_average():
    quotes = [
        _quote("buff", "100.00"),
        _quote("youshu", "102.00", raw_platform="YOUPIN"),
        _quote("c5", "110.00"),
        _quote("haloskins", "120.00"),
    ]
    val = estimate_valuation(quotes, quantity=1, now=NOW, fee_rates={"buff": "0"})
    # 排序 10000,10200,11000,12000 → 中间两数平均 10600
    assert val["median_sell_price_cents"] == 10600
    assert val["coverage"] == "multi"
    youshu = [q for q in val["platform_quotes"] if q["platform"] == "youshu"][0]
    assert youshu["raw_platform"] == "YOUPIN"


def test_steam_independent_of_median():
    quotes = [
        _quote("buff", "100.00"),
        _quote("steam", "999.00", raw_platform="STEAM"),
    ]
    val = estimate_valuation(quotes, quantity=1, now=NOW, fee_rates={"buff": "0"})
    assert val["median_sell_price_cents"] == 10000
    assert val["steam_sell_price_cents"] == 99900
    assert val["coverage"] == "single"


def test_non_cny_excluded():
    quotes = [
        _quote("buff", "100.00"),
        _quote("c5", "1.00", currency="USD"),
        _quote("haloskins", "80.00", currency="UNKNOWN"),
    ]
    val = estimate_valuation(quotes, quantity=1, now=NOW, fee_rates={"buff": "0"})
    assert val["median_sell_price_cents"] == 10000
    assert "currency_not_cny" in val["reasons"]
    excluded = [q for q in val["platform_quotes"] if not q["included_in_median"]]
    assert any("currency_not_cny" in q["exclusion_reasons"] for q in excluded)


def test_stale_quote_excluded():
    stale_at = "2026-12-17T12:00:00Z"
    quotes = [
        _quote("buff", "100.00"),
        _quote("c5", "50.00", fetched_at=stale_at),
    ]
    val = estimate_valuation(quotes, quantity=1, now=NOW, fee_rates={"buff": "0"})
    assert val["median_sell_price_cents"] == 10000
    assert "stale" in val["reasons"]
    assert val["coverage"] == "single"


def test_outlier_excluded():
    quotes = [
        _quote("buff", "100.00"),
        _quote("youshu", "102.00"),
        _quote("c5", "101.00"),
        _quote("haloskins", "5000.00"),
    ]
    val = estimate_valuation(quotes, quantity=1, now=NOW, fee_rates={"buff": "0"})
    assert val["median_sell_price_cents"] == 10100
    assert "outlier" in val["reasons"]
    assert val["coverage"] == "multi"


def test_missing_time_and_missing_price_are_none_not_zero():
    quotes = [
        {
            "market_hash_name": NAME,
            "platform": "buff",
            "raw_platform": "BUFF",
            "sell_price": None,
            "bid_price": None,
            "currency": "CNY",
            "update_time": None,
            "fetched_at": None,
        }
    ]
    val = estimate_valuation(quotes, quantity=3, now=NOW)
    assert val["median_sell_price_cents"] is None
    assert val["median_market_value_cents"] is None
    assert val["unknown_price_quantity"] == 3
    assert val["coverage"] == "none"
    assert val["stale"] is True
    assert "missing_time" in val["reasons"] or "no_sell_price" in val["reasons"]


def test_quick_sale_highest_bid_and_fee_known():
    quotes = [
        _quote("buff", "120.00", bid="100.00", bid_count=10),
        _quote("c5", "121.00", bid="110.00", bid_count=4),
    ]
    val = estimate_valuation(
        quotes,
        quantity=6,
        now=NOW,
        fee_rates={"c5": "0.025", "buff": "0.025"},
        tradable=True,
    )
    assert val["quick_sale_bid_source"] == "c5"
    assert val["quick_sale_gross_per_item_cents"] == 11000
    assert val["quick_sale_per_item_cents"] == 10725  # 11000 * 0.975
    assert val["fee_known"] is True
    assert val["depth_known"] is True
    assert val["quick_sale_known_quantity"] == 4
    assert val["quick_sale_total_cents"] == 10725 * 4
    assert val["quick_sale_coverage"] == pytest.approx(4 / 6)


def test_quick_sale_depth_unknown_single_item_reference():
    quotes = [_quote("buff", "120.00", bid="100.00", bid_count=None)]
    val = estimate_valuation(
        quotes, quantity=5, now=NOW, fee_rates={"buff": "0.02"}, tradable=True
    )
    assert val["depth_known"] is False
    assert val["quick_sale_total_cents"] is None
    assert val["quick_sale_known_quantity"] == 0
    assert val["quick_sale_per_item_cents"] == 9800
    assert "depth_unknown" in val["reasons"]


def test_quick_sale_fee_unknown():
    quotes = [_quote("buff", "120.00", bid="100.00", bid_count=8)]
    val = estimate_valuation(quotes, quantity=2, now=NOW, tradable=True)
    assert val["fee_known"] is False
    assert val["quick_sale_per_item_cents"] == 10000
    assert val["quick_sale_total_cents"] == 20000
    assert "fee_unknown" in val["reasons"]


def test_restricted_quantity_untradable_unknown_and_locked():
    quotes = [_quote("buff", "120.00", bid="100.00", bid_count=8)]
    fees = {"buff": "0"}
    locked = estimate_valuation(
        quotes,
        quantity=3,
        now=NOW,
        fee_rates=fees,
        tradable=True,
        locked_until="2026-12-20T00:00:00Z",
    )
    unknown = estimate_valuation(
        quotes, quantity=3, now=NOW, fee_rates=fees, tradable=None
    )
    blocked = estimate_valuation(
        quotes, quantity=3, now=NOW, fee_rates=fees, tradable=False
    )
    unlocked = estimate_valuation(
        quotes,
        quantity=3,
        now=NOW,
        fee_rates=fees,
        tradable=True,
        locked_until="2026-12-19T11:00:00Z",
    )
    for val in (locked, unknown, blocked):
        assert val["restricted_quantity"] == 3
        assert val["quick_sale_known_quantity"] == 0
        assert val["quick_sale_coverage"] == 0.0
    assert unlocked["restricted_quantity"] == 0
    assert unlocked["quick_sale_known_quantity"] == 3


def test_valuation_portfolio_partial_unpriced_and_merge():
    holdings = [
        {"item_id": "a", "market_hash_name": NAME, "quantity": 2, "tradable": True},
        {"item_id": "b", "market_hash_name": NAME, "quantity": 1, "tradable": True},
        {
            "item_id": "c",
            "market_hash_name": "Glock-18 | Fade (Factory New)",
            "quantity": 4,
            "tradable": True,
        },
    ]
    quotes = {
        NAME: [_quote("buff", "100.00", bid="90.00", bid_count=10)],
    }
    port = valuation_portfolio(
        quotes, holdings, now=NOW, fee_rates={"buff": "0"}
    )
    assert port["items"][NAME]["quantity"] == 3
    assert port["priced_quantity"] == 3
    assert port["unpriced_quantity"] == 4
    assert port["total_market_value_cents"] == 30000
    assert port["coverage"] == pytest.approx(3 / 7)
    assert port["single_source_quantity"] == 3


def test_cost_edit_does_not_affect_tracking():
    valuations = {
        NAME: estimate_valuation(
            [_quote("buff", "120.00")], quantity=2, now=NOW, fee_rates={"buff": "0"}
        )
    }
    holding = {
        "item_id": "itm1",
        "market_hash_name": NAME,
        "quantity": 2,
        "acquired_price_cents": 8000,
        "tracking_base_price_cents": 10000,
    }
    before = compute_cost_and_tracking([holding], valuations, now=NOW)
    holding_edited = dict(holding)
    holding_edited["acquired_price_cents"] = 5000
    after = compute_cost_and_tracking([holding_edited], valuations, now=NOW)
    assert before["tracking_pnl_cents"] == after["tracking_pnl_cents"] == 4000
    assert before["items"]["itm1"]["pnl_cents"] == 8000
    assert after["items"]["itm1"]["pnl_cents"] == 14000
    assert after["items"]["itm1"]["tracking_pnl_cents"] == 4000


def test_tracking_and_unknown_cost_coverage():
    valuations = {
        NAME: {
            "median_sell_price_cents": 12000,
            "median_market_value_cents": 24000,
        }
    }
    holdings = [
        {
            "item_id": "k",
            "market_hash_name": NAME,
            "quantity": 1,
            "acquired_price_cents": 10000,
            "tracking_base_price_cents": 11000,
        },
        {
            "item_id": "u",
            "market_hash_name": NAME,
            "quantity": 1,
            "acquired_price_cents": None,
            "tracking_base_price_cents": None,
        },
    ]
    result = compute_cost_and_tracking(holdings, valuations, now=NOW)
    assert result["cost_known_cents"] == 10000
    assert result["cost_unknown_market_value_cents"] == 12000
    assert result["cost_coverage"] == pytest.approx(0.5)
    assert result["tracking_pnl_cents"] == 1000
    assert result["items"]["u"]["pnl_cents"] is None
    assert result["items"]["k"]["market_value_cents"] == 12000


def test_acceptance_day_pnl_fixed_example():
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
    result = compute_day_pnl(
        segments, flows, business_date="2026-12-19", benchmark=None
    )
    assert result["market_change_cents"] == 5000
    assert result["inflow_cents"] == 50000
    assert result["outflow_cents"] == 0
    assert result["market_return"] == pytest.approx(0.05)
    assert result["start_value_cents"] == 100000
    assert result["end_value_cents"] == 155000
    assert result["flow_adjusted"] is True


def test_day_pnl_pure_inflow_no_market_gain():
    segments = [
        {"at": "2026-12-18T16:00:00Z", "market_value_cents": 100000},
        {"at": "2026-12-19T04:00:00Z", "market_value_cents": 150000},
    ]
    flows = [
        {
            "at": "2026-12-19T04:00:00Z",
            "type": "in",
            "quantity": 1,
            "price_cents": 50000,
            "item_id": "n",
            "market_hash_name": NAME,
        }
    ]
    result = compute_day_pnl(segments, flows, business_date="2026-12-19")
    assert result["market_change_cents"] == 0
    assert result["inflow_cents"] == 50000
    assert result["market_return"] == pytest.approx(0.0)


def test_day_pnl_outflow_and_decline():
    decline = compute_day_pnl(
        [
            {"at": "2026-12-18T16:00:00Z", "market_value_cents": 100000},
            {"at": "2026-12-19T08:00:00Z", "market_value_cents": 90000},
        ],
        [],
        business_date="2026-12-19",
        benchmark=[{"at": "2026-12-18T16:00:00Z", "index": 100}, {"at": "2026-12-19T08:00:00Z", "index": 99}],
    )
    assert decline["market_change_cents"] == -10000
    assert decline["market_return"] == pytest.approx(-0.10)
    outflow = compute_day_pnl(
        [
            {"at": "2026-12-18T16:00:00Z", "market_value_cents": 100000},
            {"at": "2026-12-19T08:00:00Z", "market_value_cents": 80000},
        ],
        [
            {
                "at": "2026-12-19T08:00:00Z",
                "type": "out",
                "quantity": 1,
                "price_cents": 20000,
                "item_id": "x",
                "market_hash_name": NAME,
            }
        ],
        business_date="2026-12-19",
    )
    assert outflow["outflow_cents"] == 20000
    assert outflow["market_change_cents"] == 0


def test_day_pnl_missing_baseline_zero_denominator_insufficient_and_no_benchmark():
    missing = compute_day_pnl(
        [{"at": "2026-12-18T16:00:00Z", "positions": [{"item_id": "a", "market_hash_name": NAME, "quantity": 1, "price_cents": None}]}],
        [],
        business_date="2026-12-19",
    )
    assert missing["market_return"] is None
    assert "no_baseline" in missing["reasons"]

    zero = compute_day_pnl(
        [
            {"at": "2026-12-18T16:00:00Z", "market_value_cents": 0},
            {"at": "2026-12-19T08:00:00Z", "market_value_cents": 10000},
        ],
        [],
        business_date="2026-12-19",
        benchmark=[{"at": "2026-12-18T16:00:00Z", "index": 1}, {"at": "2026-12-19T08:00:00Z", "index": 1}],
    )
    assert zero["market_return"] is None
    assert "zero_denominator" in zero["reasons"]

    insuff = compute_day_pnl(
        [
            {"at": "2026-12-18T16:00:00Z", "market_value_cents": 100000},
            {"at": "2026-12-19T08:00:00Z", "market_value_cents": 105000},
        ],
        [],
        business_date="2026-12-19",
        sample_insufficient=True,
        benchmark=[{"at": "2026-12-18T16:00:00Z", "index": 1}, {"at": "2026-12-19T08:00:00Z", "index": 1.01}],
    )
    assert insuff["market_return"] is None
    assert "insufficient_samples" in insuff["reasons"]

    no_bench = compute_day_pnl(
        [
            {"at": "2026-12-18T16:00:00Z", "market_value_cents": 100000},
            {"at": "2026-12-19T08:00:00Z", "market_value_cents": 105000},
        ],
        [],
        business_date="2026-12-19",
        benchmark=None,
    )
    assert no_bench["benchmark_return"] is None
    assert no_bench["excess_return"] is None
    assert "no_benchmark" in no_bench["reasons"]


def test_day_pnl_mixed_segments_and_positions_format():
    segments = [
        {
            "at": "2026-12-18T16:00:00Z",
            "positions": [
                {"item_id": "a", "market_hash_name": NAME, "quantity": 2, "price_cents": 50000}
            ],
        },
        {
            "at": "2026-12-19T03:00:00Z",
            "positions": [
                {"item_id": "a", "market_hash_name": NAME, "quantity": 2, "price_cents": 52500}
            ],
        },
        {
            "at": "2026-12-19T07:00:00Z",
            "positions": [
                {"item_id": "a", "market_hash_name": NAME, "quantity": 2, "price_cents": 52500},
                {"item_id": "b", "market_hash_name": NAME, "quantity": 1, "price_cents": 50000},
            ],
            "flows": [
                {
                    "type": "in",
                    "item_id": "b",
                    "market_hash_name": NAME,
                    "quantity": 1,
                    "price_cents": 50000,
                }
            ],
        },
    ]
    result = compute_day_pnl(segments, [], business_date="2026-12-19")
    assert result["start_value_cents"] == 100000
    assert result["end_value_cents"] == 155000
    assert result["market_change_cents"] == 5000
    assert result["inflow_cents"] == 50000
    assert result["market_return"] == pytest.approx(0.05)


def test_benchmark_series_alignment_and_range():
    assert RANGE_SECONDS["7d"] == 7 * 86400
    portfolio = [
        {"at": "2026-12-12T12:00:00Z", "market_value_cents": 100000},
        {"at": "2026-12-15T12:00:00Z", "market_value_cents": 110000},
        {"at": "2026-12-19T12:00:00Z", "market_value_cents": 105000},
    ]
    bench = [
        {"at": "2026-12-12T12:00:00Z", "index": 1000},
        {"at": "2026-12-19T12:00:00Z", "index": 1010},
    ]
    series = benchmark_series(bench, portfolio, range_key="7d")
    assert series["range"] == "7d"
    assert series["series"]
    assert series["series"][0]["portfolio_return"] == pytest.approx(0.0)
    assert series["gaps"] is True  # 中间缺大盘点
    empty = benchmark_series([{"at": NOW, "index": 1}], portfolio, range_key="7d")
    assert empty["series"] == []
    assert empty["gaps"] is True


def test_business_date_shanghai_boundary():
    assert business_date_of("2026-12-18T15:59:00Z") == "2026-12-18"
    assert business_date_of("2026-12-18T16:00:00Z") == "2026-12-19"
    assert business_date_of("2026-12-19T00:00:00+08:00") == "2026-12-19"


def test_money_precision_cents_not_binary_float():
    assert yuan_to_cents("0.1") + yuan_to_cents("0.2") == 30
    assert yuan_to_cents(0.1) + yuan_to_cents(0.2) == 30
    val = estimate_valuation(
        [_quote("buff", "0.10"), _quote("c5", "0.20")],
        quantity=1,
        now=NOW,
        fee_rates={"buff": "0", "c5": "0"},
    )
    assert val["median_sell_price_cents"] == 15


def _low_series():
    closes = [200 - i for i in range(57)] + [100, 101, 102]
    return _bars(closes)


def test_low_percentile_trigger_and_not_trigger():
    sig = signal_low_percentile(
        _low_series(), subject=NAME, relation="watchlist", now=NOW, params=None
    )
    assert sig is not None
    assert sig["signal_type"] == "low_percentile_reversal"
    assert sig["direction"] == "observe"
    assert sig["counter_evidence"]
    high = signal_low_percentile(
        _bars([100 + i for i in range(60)]),
        subject=NAME,
        relation="watchlist",
        now=NOW,
        params=None,
    )
    assert high is None


def test_low_percentile_insufficient_and_stale():
    short = signal_low_percentile(
        _bars([100, 99, 98]), subject=NAME, relation="holding", now=NOW, params=None
    )
    assert short is None
    stale_now = "2026-12-22T12:00:00Z"
    stale = signal_low_percentile(
        _low_series(), subject=NAME, relation="holding", now=stale_now, params=None
    )
    assert stale is not None
    assert stale["degraded"] is True
    assert stale["direction"] == "observe"
    assert "stale" in stale["degrade_reasons"]


def test_target_hit_but_bids_declining_observe_only():
    prices = _low_series()
    # 将收盘视为分：最后约 102
    for bar in prices:
        bar["close"] = bar["close"] * 100
        bar["high"] = bar["close"]
        bar["value"] = bar["close"]
    bids = [
        {"time": "2026-12-18T12:00:00Z", "bid_price_cents": 11000},
        {"time": "2026-12-19T12:00:00Z", "bid_price_cents": 10000},
    ]
    sig = signal_low_percentile(
        prices,
        subject=NAME,
        relation="watchlist",
        now=NOW,
        params=None,
        bids=bids,
        target_price_cents=10300,
    )
    assert sig is not None
    assert sig["direction"] == "observe"
    assert "首次跌至目标价，但求购价仍在下行，仅提示到价" in sig["trigger_text"]


def _breakout_series():
    closes = [100.0] * 58 + [102.0, 103.0]
    return _bars(closes)


def test_breakout_trigger_not_trigger_and_no_volume_wording():
    sig = signal_breakout(
        _breakout_series(), subject=NAME, relation="discovered", now=NOW, params=None
    )
    assert sig is not None
    assert sig["signal_type"] == "breakout_persistence"
    assert "突破且连续收于突破位上方，持续性待复核" in sig["trigger_text"]
    assert "无成交量数据" in sig["risks"]
    text = _all_text(sig)
    assert "成交量" not in text.replace("无成交量数据", "")
    assert "放量" not in text
    flat = signal_breakout(
        _bars([100.0] * 60), subject=NAME, relation="discovered", now=NOW, params=None
    )
    assert flat is None


def test_breakout_insufficient_and_stale():
    assert (
        signal_breakout(_bars([100, 110]), subject=NAME, relation="holding", now=NOW, params=None)
        is None
    )
    stale = signal_breakout(
        _breakout_series(),
        subject=NAME,
        relation="holding",
        now="2026-12-22T12:00:00Z",
        params=None,
    )
    assert stale is not None
    assert stale["degraded"] is True
    assert stale["direction"] == "observe"


def test_relative_strength_strong_weak_and_insufficient_benchmark():
    asset = _bars([100 + i for i in range(30)])  # 上涨
    bench_flat = _bars([100.0] * 30)
    strong_hold = signal_relative_strength(
        asset, bench_flat, subject=NAME, relation="holding", now=NOW, params=None
    )
    assert strong_hold is not None
    assert strong_hold["direction"] == "hold"
    strong_disc = signal_relative_strength(
        asset, bench_flat, subject=NAME, relation="discovered", now=NOW, params=None
    )
    assert strong_disc["direction"] == "observe"
    weak_asset = _bars([130 - i for i in range(30)])
    weak = signal_relative_strength(
        weak_asset, bench_flat, subject=NAME, relation="holding", now=NOW, params=None
    )
    assert weak is not None
    assert weak["direction"] == "trim"
    missing = signal_relative_strength(
        asset, [], subject=NAME, relation="holding", now=NOW, params=None
    )
    assert missing is None


def test_relative_strength_stale_degraded():
    asset = _bars([100 + i for i in range(30)])
    bench = _bars([100.0] * 30)
    sig = signal_relative_strength(
        asset,
        bench,
        subject=NAME,
        relation="holding",
        now="2026-12-22T12:00:00Z",
        params=None,
    )
    assert sig is not None
    assert sig["degraded"] is True
    assert sig["direction"] == "observe"


def test_spread_trigger_fee_unknown_degraded_and_wording():
    quotes = [
        _quote("buff", "100.00", bid="90.00", bid_count=3),
        _quote("c5", "120.00", bid="110.00", bid_count=4),
    ]
    known = signal_cross_platform_spread(
        quotes,
        subject=NAME,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates={"c5": "0.01", "buff": "0.01"},
    )
    assert known is not None
    assert known["direction"] == "observe"
    assert "非确定利润" in known["trigger_text"]
    unknown = signal_cross_platform_spread(
        quotes, subject=NAME, relation="discovered", now=NOW, params=None, fee_rates=None
    )
    assert unknown is not None
    assert unknown["degraded"] is True
    assert "税费前" in unknown["trigger_text"]
    assert "手续费未知" in unknown["risks"]
    text = _all_text(known) + _all_text(unknown)
    assert "成交量" not in text
    assert "放量" not in text
    tight = signal_cross_platform_spread(
        [
            _quote("buff", "100.00", bid="99.00", bid_count=3),
            _quote("c5", "100.50", bid="99.50", bid_count=3),
        ],
        subject=NAME,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates={"buff": "0", "c5": "0"},
    )
    assert tight is None


def test_spread_stale_or_unknown_depth():
    quotes = [
        _quote("buff", "100.00", bid="90.00", bid_count=3),
        _quote("c5", "120.00", bid="110.00", bid_count=None),
    ]
    sig = signal_cross_platform_spread(
        quotes,
        subject=NAME,
        relation="holding",
        now=NOW,
        params=None,
        fee_rates={"c5": "0", "buff": "0"},
    )
    assert sig is not None
    assert sig["degraded"] is True
    assert "求购深度未知" in sig["risks"]
    assert sig["direction"] == "observe"


def test_resolve_conflicts_keeps_signals_and_summarizes_observe():
    signals = [
        {
            "subject": NAME,
            "direction": "hold",
            "degraded": False,
            "counter_evidence": ["相对强势可能回吐"],
            "signal_type": "relative_strength",
        },
        {
            "subject": NAME,
            "direction": "trim",
            "degraded": False,
            "counter_evidence": ["弱势可能是噪声"],
            "signal_type": "relative_strength",
        },
    ]
    resolved = resolve_conflicts(signals)
    assert len(resolved) == 2
    assert all(item["direction_summary"] == "observe" for item in resolved)
    assert all(
        any("冲突" in c or "观察" in c for c in item["counter_evidence"]) for item in resolved
    )


def test_params_version_and_merge():
    merged = merge_params({"low_percentile": {"threshold": 0.15}})
    assert merged["low_percentile"]["threshold"] == 0.15
    assert merged["low_percentile"]["window"] == 60
    ver = params_version(merged)
    assert ver.startswith("signals-v1:")


def test_replay_no_future_data_and_append_does_not_change_history():
    base = _breakout_series()
    as_of = base[-1]["time"]
    future = {
        "time": "2026-12-20T12:00:00Z",
        "close": 1000.0,
        "high": 1000.0,
        "value": 1000.0,
    }
    first = replay(signal_breakout, base, as_of=as_of, step=1, subject=NAME, relation="discovered")
    second = replay(
        signal_breakout,
        base + [future],
        as_of=as_of,
        step=1,
        subject=NAME,
        relation="discovered",
    )
    assert first["sample_size"] == second["sample_size"] == len(base)
    assert [row["signal"] for row in first["rows"]] == [row["signal"] for row in second["rows"]]
    clock = ReplayClock(as_of)
    assert all(parse_visible(clock, base + [future]))
    # 回放过程中若函数偷看未来暴涨，截断序列的末信号会与完整未来序列不同；此处强制截断后一致
    leaked = signal_breakout(
        base + [future], subject=NAME, relation="discovered", now=as_of, params=None
    )
    truncated = signal_breakout(base, subject=NAME, relation="discovered", now=as_of, params=None)
    assert leaked == truncated


def parse_visible(clock: ReplayClock, series: list[dict]) -> list[bool]:
    visible = clock.visible(series)
    return [row["time"] <= clock.as_of for row in visible]


def test_evaluate_item_returns_only_triggered():
    signals = evaluate_item(
        NAME,
        "watchlist",
        prices=_low_series(),
        quotes=[
            _quote("buff", "100.00", bid="90.00"),
            _quote("c5", "130.00", bid="120.00"),
        ],
        now=NOW,
        fee_rates={"buff": "0", "c5": "0"},
    )
    types = {s["signal_type"] for s in signals}
    assert "low_percentile_reversal" in types
    assert all(s is not None for s in signals)


def test_steam_stale_still_displayed():
    quotes = [
        _quote("buff", "100.00"),
        _quote("steam", "80.00", fetched_at="2026-12-17T12:00:00Z"),
    ]
    val = estimate_valuation(quotes, quantity=1, now=NOW, fee_rates={"buff": "0"})
    assert val["steam_sell_price_cents"] == 8000
    assert "steam_stale" in val["reasons"]


def test_platform_not_in_scope_excluded():
    quotes = [
        _quote("buff", "100.00"),
        _quote("dmarket", "10.00", raw_platform="DMARKET"),
    ]
    val = estimate_valuation(quotes, quantity=1, now=NOW, fee_rates={"buff": "0"})
    assert val["median_sell_price_cents"] == 10000
    assert "platform_not_in_scope" in val["reasons"]


def test_no_quotes_stale_true():
    val = estimate_valuation([], quantity=2, now=NOW)
    assert val["stale"] is True
    assert val["median_sell_price_cents"] is None
    assert val["median_market_value_cents"] is None
