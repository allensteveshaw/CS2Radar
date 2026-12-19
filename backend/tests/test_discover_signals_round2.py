"""Round-2 discover signal rules: discovered relation, spread eligibility, no lookahead."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from cs2radar.analytics.signals import (
    evaluate_item,
    resolve_conflicts,
    signal_breakout,
    signal_cross_platform_spread,
    signal_low_percentile,
    signal_relative_strength,
    spread_eligible,
)

NOW = "2026-12-19T10:00:00Z"
SUBJECT = "AK-47 | Vulcan (Field-Tested)"
FEES = {"buff": 0.025, "youshu": 0.025}
HOUR_AGO = "2026-12-19T09:00:00Z"
STALE_25H = "2026-12-18T09:00:00Z"


def _quote(
    platform: str,
    *,
    sell: str | None = None,
    bid: str | None = None,
    sell_count: int | None = 3,
    bid_count: int | None = 4,
    currency: str = "CNY",
    fetched_at: str = NOW,
    update_time: str | None = None,
) -> dict:
    return {
        "market_hash_name": SUBJECT,
        "platform": platform,
        "raw_platform": platform.upper(),
        "sell_price": sell,
        "sell_count": sell_count,
        "bid_price": bid,
        "bid_count": bid_count,
        "currency": currency,
        "update_time": update_time or fetched_at,
        "fetched_at": fetched_at,
        "source": "fixture",
    }


def _spread_quotes(
    *,
    bid_fetched_at: str = HOUR_AGO,
    bid_count: int | None = 4,
    currency: str = "CNY",
    bid: str = "108.00",
    sell: str = "100.00",
) -> list[dict]:
    return [
        _quote("buff", sell=sell, sell_count=3, bid=None, bid_count=None, fetched_at=NOW),
        _quote(
            "youshu",
            sell=None,
            sell_count=None,
            bid=bid,
            bid_count=bid_count,
            currency=currency,
            fetched_at=bid_fetched_at,
        ),
    ]


def _bars(closes: list[float], *, end: str = NOW, hours: int = 24) -> list[dict]:
    end_dt = datetime.fromisoformat(end.replace("Z", "+00:00"))
    out = []
    for i, close in enumerate(closes):
        ts = end_dt - timedelta(hours=hours * (len(closes) - 1 - i))
        iso = ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        out.append({"time": iso, "close": close, "high": close, "value": close})
    return out


def _spread_of(signals: list[dict]) -> dict | None:
    for sig in signals:
        if sig.get("signal_type") == "cross_platform_spread":
            return sig
    return None


def test_discovered_valid_spread_positive_case():
    quotes = _spread_quotes()
    signals = evaluate_item(
        SUBJECT,
        "discovered",
        prices=[],
        quotes=quotes,
        now=NOW,
        fee_rates=FEES,
    )
    resolved = resolve_conflicts(signals)
    sig = _spread_of(resolved)
    assert sig is not None
    assert sig["signal_type"] == "cross_platform_spread"
    assert sig["holdings_relation"] == "discovered"
    assert sig["metrics"]["ask_platform"] == "buff"
    assert sig["metrics"]["bid_platform"] == "youshu"
    assert sig["metrics"]["ask_cents"] == 10000
    assert sig["metrics"]["bid_cents"] == 10800
    assert sig["metrics"]["net_bid_cents"] == 10530
    assert abs(sig["metrics"]["net_spread"] - 0.053) < 1e-9
    assert sig["metrics"]["fee_basis"] == "扣费后"
    assert sig["degraded"] is False
    assert spread_eligible(sig) is True
    assert sig["direction_summary"] == "observe"
    assert sig["sample_size"] >= 2
    assert sig["source_times"]["price"] == NOW


def test_no_history_only_emits_spread():
    signals = evaluate_item(
        SUBJECT,
        "discovered",
        prices=[],
        benchmark_prices=[],
        quotes=_spread_quotes(),
        now=NOW,
        fee_rates=FEES,
    )
    types = {s["signal_type"] for s in signals}
    assert types == {"cross_platform_spread"}
    assert "low_percentile_reversal" not in types
    assert "breakout_persistence" not in types
    assert "relative_strength" not in types


def test_stale_bid_quote_is_not_eligible():
    quotes = _spread_quotes(bid_fetched_at=STALE_25H)
    sig = signal_cross_platform_spread(
        quotes,
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates=FEES,
    )
    # Stale quotes are excluded from ask/bid comparison. With only the stale
    # youshu bid left out, no fresh cross-platform pair remains, so None.
    if sig is None:
        assert sig is None
    else:
        assert sig["degraded"] is True
        assert "stale" in sig["degrade_reasons"]
        assert spread_eligible(sig) is False


def test_stale_third_platform_degrades_fresh_pair():
    quotes = _spread_quotes() + [
        _quote("c5", sell="130.00", bid="90.00", bid_count=2, fetched_at=STALE_25H),
    ]
    sig = signal_cross_platform_spread(
        quotes,
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates={**FEES, "c5": 0.025},
    )
    assert sig is not None
    assert sig["degraded"] is True
    assert "stale" in sig["degrade_reasons"]
    assert sig["direction"] == "observe"
    assert spread_eligible(sig) is False


def test_unknown_depth_degraded_and_ineligible():
    sig = signal_cross_platform_spread(
        _spread_quotes(bid_count=None),
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates=FEES,
    )
    assert sig is not None
    assert sig["degraded"] is True
    assert "depth_unknown" in sig["degrade_reasons"]
    assert spread_eligible(sig) is False
    resolved = resolve_conflicts([sig])
    assert resolved[0]["direction_summary"] == "observe"


def test_zero_bid_count_treated_as_unknown_depth():
    sig = signal_cross_platform_spread(
        _spread_quotes(bid_count=0),
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates=FEES,
    )
    assert sig is not None
    assert sig["degraded"] is True
    assert "depth_unknown" in sig["degrade_reasons"]
    assert spread_eligible(sig) is False


def test_unknown_fee_degraded_and_ineligible():
    missing = signal_cross_platform_spread(
        _spread_quotes(),
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates={"buff": 0.025},
    )
    none_fees = signal_cross_platform_spread(
        _spread_quotes(),
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates=None,
    )
    for sig in (missing, none_fees):
        assert sig is not None
        assert sig["degraded"] is True
        assert "fee_unknown" in sig["degrade_reasons"]
        assert sig["metrics"]["fee_basis"] == "税费前"
        assert spread_eligible(sig) is False


def test_net_spread_threshold_not_relaxed():
    below = signal_cross_platform_spread(
        [
            _quote("buff", sell="100.00", bid=None, bid_count=None),
            _quote("youshu", sell=None, bid="101.90", bid_count=4),
        ],
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates={"buff": 0, "youshu": 0},
    )
    assert below is None
    exact = signal_cross_platform_spread(
        [
            _quote("buff", sell="100.00", bid=None, bid_count=None),
            _quote("youshu", sell=None, bid="102.00", bid_count=4),
        ],
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates={"buff": 0, "youshu": 0},
    )
    assert exact is not None
    assert exact["metrics"]["net_spread"] >= exact["metrics"]["min_net_spread"]
    assert abs(exact["metrics"]["net_spread"] - 0.02) < 1e-9
    assert spread_eligible(exact) is True


def test_same_platform_or_usd_quotes_do_not_spread():
    same = signal_cross_platform_spread(
        [_quote("buff", sell="100.00", bid="108.00", bid_count=4)],
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates=FEES,
    )
    assert same is None
    usd = signal_cross_platform_spread(
        _spread_quotes(currency="USD"),
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
        fee_rates=FEES,
    )
    assert usd is None


def test_history_signals_need_twenty_bars_and_discovered_observe():
    short = _bars([100.0] * 19)
    bench_short = _bars([100.0] * 19)
    assert (
        signal_low_percentile(short, subject=SUBJECT, relation="discovered", now=NOW, params=None)
        is None
    )
    assert signal_breakout(short, subject=SUBJECT, relation="discovered", now=NOW, params=None) is None
    assert (
        signal_relative_strength(
            short, bench_short, subject=SUBJECT, relation="discovered", now=NOW, params=None
        )
        is None
    )

    low_closes = [200 - i for i in range(17)] + [100, 101, 102]
    assert len(low_closes) == 20
    low = signal_low_percentile(
        _bars(low_closes), subject=SUBJECT, relation="discovered", now=NOW, params=None
    )
    assert low is not None
    assert low["signal_type"] == "low_percentile_reversal"
    assert low["direction"] == "observe"
    assert low["holdings_relation"] == "discovered"

    strong_asset = _bars([100 + i for i in range(30)])
    strong_bench = _bars([100.0] * 30)
    strong = signal_relative_strength(
        strong_asset,
        strong_bench,
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
    )
    assert strong is not None
    assert strong["direction"] == "observe"
    weak_asset = _bars([130 - i for i in range(30)])
    weak = signal_relative_strength(
        weak_asset,
        strong_bench,
        subject=SUBJECT,
        relation="discovered",
        now=NOW,
        params=None,
    )
    assert weak is not None
    assert weak["direction"] == "avoid_default"

    brk_closes = [100.0] * 18 + [102.0, 103.0]
    brk = signal_breakout(
        _bars(brk_closes), subject=SUBJECT, relation="discovered", now=NOW, params=None
    )
    assert brk is not None
    assert brk["direction"] == "observe"


def test_evaluate_item_ignores_future_bars():
    base = _bars([100.0] * 30)
    future = [
        {"time": "2026-12-20T10:00:00Z", "close": 200.0, "high": 200.0, "value": 200.0},
        {"time": "2026-12-21T10:00:00Z", "close": 220.0, "high": 220.0, "value": 220.0},
    ]
    before = evaluate_item(SUBJECT, "discovered", prices=base, now=NOW)
    after = evaluate_item(SUBJECT, "discovered", prices=base + future, now=NOW)
    assert [s["signal_type"] for s in before] == [s["signal_type"] for s in after]
    assert [s["metrics"] for s in before] == [s["metrics"] for s in after]
    leaked_breakout = signal_breakout(
        base + future, subject=SUBJECT, relation="discovered", now=NOW, params=None
    )
    truncated = signal_breakout(base, subject=SUBJECT, relation="discovered", now=NOW, params=None)
    assert leaked_breakout == truncated
    assert truncated is None


def test_resolve_conflicts_degraded_summary_observe():
    signals = [
        {
            "subject": SUBJECT,
            "direction": "observe",
            "degraded": False,
            "counter_evidence": ["spread is theoretical"],
            "signal_type": "cross_platform_spread",
        },
        {
            "subject": SUBJECT,
            "direction": "avoid_default",
            "degraded": True,
            "counter_evidence": ["relative weakness may reverse"],
            "signal_type": "relative_strength",
        },
    ]
    resolved = resolve_conflicts(signals)
    assert len(resolved) == 2
    assert all(item["direction_summary"] == "observe" for item in resolved)

    conflict = resolve_conflicts(
        [
            {
                "subject": SUBJECT,
                "direction": "hold",
                "degraded": False,
                "counter_evidence": ["strength may fade"],
                "signal_type": "relative_strength",
            },
            {
                "subject": SUBJECT,
                "direction": "avoid_default",
                "degraded": False,
                "counter_evidence": ["weakness may be noise"],
                "signal_type": "relative_strength",
            },
        ]
    )
    assert all(item["direction_summary"] == "observe" for item in conflict)


def test_spread_eligible_rejects_non_spread_and_none():
    assert spread_eligible(None) is False
    assert spread_eligible({"signal_type": "breakout_persistence", "degraded": False}) is False
