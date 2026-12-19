"""Round-2 flow-adjusted performance series tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from cs2radar.analytics.pnl import benchmark_series, flow_adjusted_return, flow_adjusted_series

T0 = "2026-12-17T12:00:00Z"
T1 = "2026-12-18T12:00:00Z"
T2 = "2026-12-19T12:00:00Z"
T_MID = "2026-12-19T06:00:00Z"
NAME_A = "AK-47 | Case Hardened (Field-Tested)"
NAME_NEW = "AWP | Asiimov (Field-Tested)"


def _flat_bench(*times: str, value: float = 1000.0) -> list[dict]:
    return [{"at": ts, "index": value} for ts in times]


def _snap(at: str, value: int | None, positions: list[dict] | None = None) -> dict:
    payload = {"at": at, "market_value_cents": value, "positions": positions or []}
    return payload


def test_user_example_inflow_is_not_counted_as_return():
    snapshots = [
        _snap(
            T0,
            100000,
            [{"item_id": "a", "market_hash_name": NAME_A, "quantity": 1, "price_cents": 100000}],
        ),
        _snap(
            T1,
            105000,
            [{"item_id": "a", "market_hash_name": NAME_A, "quantity": 1, "price_cents": 105000}],
        ),
        _snap(
            T2,
            155000,
            [
                {"item_id": "a", "market_hash_name": NAME_A, "quantity": 1, "price_cents": 105000},
                {"item_id": "new", "market_hash_name": NAME_NEW, "quantity": 1, "price_cents": 50000},
            ],
        ),
    ]
    flows = [
        {
            "at": T2,
            "type": "in",
            "item_id": "new",
            "market_hash_name": NAME_NEW,
            "quantity": 1,
            "price_cents": 50000,
        }
    ]
    bench = _flat_bench(T0, T1, T2, value=1000)
    result = flow_adjusted_series(snapshots, flows, bench, range_key="all")
    last = result["series"][-1]
    assert last["portfolio_return"] == pytest.approx(0.05)
    assert result["total_portfolio_return"] == pytest.approx(0.05)
    assert result["market_change_cents"] == 5000
    assert result["inflow_cents"] == 50000
    assert result["outflow_cents"] == 0
    assert last["benchmark_return"] == pytest.approx(0.0)
    assert result["total_benchmark_return"] == pytest.approx(0.0)
    assert last["excess_return"] == pytest.approx(0.05)
    assert result["total_excess_return"] == pytest.approx(0.05)

    raw = benchmark_series(
        bench,
        [
            {"at": T0, "market_value_cents": 100000},
            {"at": T1, "market_value_cents": 105000},
            {"at": T2, "market_value_cents": 155000},
        ],
        range_key="all",
    )
    assert raw["series"][-1]["portfolio_return"] == pytest.approx(0.55)


def test_pure_inflow_without_market_move():
    snapshots = [_snap(T0, 100000), _snap(T1, 130000)]
    flows = [
        {
            "at": T1,
            "type": "in",
            "item_id": "new",
            "market_hash_name": NAME_NEW,
            "quantity": 1,
            "price_cents": 30000,
        }
    ]
    result = flow_adjusted_series(snapshots, flows, _flat_bench(T0, T1), range_key="all")
    assert result["series"][-1]["portfolio_return"] == pytest.approx(0.0)
    assert result["total_portfolio_return"] == pytest.approx(0.0)
    assert result["market_change_cents"] == 0
    assert result["inflow_cents"] == 30000
    assert result["outflow_cents"] == 0


def test_pure_outflow_without_market_move():
    snapshots = [_snap(T0, 100000), _snap(T1, 60000)]
    flows = [
        {
            "at": T1,
            "type": "out",
            "item_id": "a",
            "market_hash_name": NAME_A,
            "quantity": 1,
            "price_cents": 40000,
        }
    ]
    result = flow_adjusted_series(snapshots, flows, _flat_bench(T0, T1), range_key="all")
    assert result["series"][-1]["portfolio_return"] == pytest.approx(0.0)
    assert result["market_change_cents"] == 0
    assert result["outflow_cents"] == 40000
    assert result["inflow_cents"] == 0


def test_multi_day_chain_with_two_inflows():
    # seg1: 100000 -> 160000 with +10000 market and +50000 inflow => r=0.10
    # seg2: 160000 -> 216000 with +16000 market and +40000 inflow => r=0.10
    snapshots = [_snap(T0, 100000), _snap(T1, 160000), _snap(T2, 216000)]
    flows = [
        {
            "at": T1,
            "type": "in",
            "item_id": "n1",
            "market_hash_name": NAME_NEW,
            "quantity": 1,
            "price_cents": 50000,
        },
        {
            "at": T2,
            "type": "in",
            "item_id": "n2",
            "market_hash_name": NAME_NEW,
            "quantity": 1,
            "price_cents": 40000,
        },
    ]
    result = flow_adjusted_series(snapshots, flows, _flat_bench(T0, T1, T2), range_key="all")
    assert result["series"][1]["portfolio_return"] == pytest.approx(0.10)
    assert result["total_portfolio_return"] == pytest.approx(0.21, abs=1e-6)
    assert result["market_change_cents"] == 26000
    assert result["inflow_cents"] == 90000
    helper = flow_adjusted_return(snapshots, flows)
    assert helper["total_portfolio_return"] == pytest.approx(0.21, abs=1e-6)
    assert helper["market_change_cents"] == 26000


def test_missing_price_and_no_future_flow_price():
    missing = flow_adjusted_series(
        [_snap(T0, 100000), _snap(T1, None), _snap(T2, 110000)],
        [],
        _flat_bench(T0, T1, T2),
        range_key="all",
    )
    assert missing["series"][1]["portfolio_return"] is None
    assert missing["gaps"] is True
    assert "missing_price" in missing["reasons"]
    assert missing["total_portfolio_return"] is None
    assert missing["market_change_cents"] is None

    snapshots = [
        _snap(
            T0,
            100000,
            [{"item_id": "a", "market_hash_name": NAME_A, "quantity": 1, "price_cents": 100000}],
        ),
        _snap(
            T2,
            150000,
            [
                {"item_id": "a", "market_hash_name": NAME_A, "quantity": 1, "price_cents": 100000},
                {"item_id": "new", "market_hash_name": NAME_NEW, "quantity": 1, "price_cents": 50000},
            ],
        ),
    ]
    flows = [
        {
            "at": T_MID,
            "type": "in",
            "item_id": "new",
            "market_hash_name": NAME_NEW,
            "quantity": 1,
            "price_cents": None,
        }
    ]
    result = flow_adjusted_series(snapshots, flows, _flat_bench(T0, T2), range_key="all")
    last = result["series"][-1]["portfolio_return"]
    # Using the future right-snapshot price 50000 would incorrectly yield r=0.0.
    assert last is None
    assert result["gaps"] is True
    assert "flow_without_price" in result["reasons"]
    assert result["total_portfolio_return"] is None


def test_zero_denominator_then_restart():
    snapshots = [_snap(T0, 0), _snap(T1, 50000), _snap(T2, 55000)]
    flows = [
        {
            "at": T1,
            "type": "in",
            "item_id": "new",
            "market_hash_name": NAME_NEW,
            "quantity": 1,
            "price_cents": 50000,
        }
    ]
    result = flow_adjusted_series(snapshots, flows, _flat_bench(T0, T1, T2), range_key="all")
    assert result["series"][1]["portfolio_return"] is None
    assert "zero_denominator" in result["reasons"]
    assert result["series"][2]["portfolio_return"] == pytest.approx(0.10)
    assert result["total_portfolio_return"] == pytest.approx(0.10)
    assert result["gaps"] is True


def test_partial_outflow_and_mixed_flows():
    snapshots = [
        _snap(
            T0,
            100000,
            [{"item_id": "a", "market_hash_name": NAME_A, "quantity": 2, "price_cents": 50000}],
        ),
        _snap(
            T1,
            100000,
            [{"item_id": "a", "market_hash_name": NAME_A, "quantity": 1, "price_cents": 100000}],
        ),
    ]
    flows = [
        {
            "at": "2026-12-18T06:00:00Z",
            "type": "out",
            "item_id": "a",
            "market_hash_name": NAME_A,
            "quantity": 1,
            "price_cents": 50000,
        }
    ]
    result = flow_adjusted_series(snapshots, flows, _flat_bench(T0, T1), range_key="all")
    assert result["market_change_cents"] == 50000
    assert result["outflow_cents"] == 50000
    assert result["series"][-1]["portfolio_return"] == pytest.approx(0.50)

    mixed_snaps = [_snap(T0, 100000), _snap(T1, 115000)]
    mixed_flows = [
        {
            "at": "2026-12-18T04:00:00Z",
            "type": "in",
            "item_id": "n",
            "market_hash_name": NAME_NEW,
            "quantity": 1,
            "price_cents": 20000,
        },
        {
            "at": "2026-12-18T08:00:00Z",
            "type": "out",
            "item_id": "a",
            "market_hash_name": NAME_A,
            "quantity": 1,
            "price_cents": 10000,
        },
    ]
    mixed = flow_adjusted_series(mixed_snaps, mixed_flows, _flat_bench(T0, T1), range_key="all")
    # V1-V0-in+out = 115000-100000-20000+10000 = 5000; r=0.05
    assert mixed["market_change_cents"] == 5000
    assert mixed["inflow_cents"] == 20000
    assert mixed["outflow_cents"] == 10000
    assert mixed["total_portfolio_return"] == pytest.approx(0.05)


def test_range_window_excludes_pre_window_flows():
    snapshots = [
        _snap("2026-12-17T12:00:00Z", 100000),
        _snap("2026-12-18T12:00:00Z", 130000),
        _snap("2026-12-19T12:00:00Z", 136500),
    ]
    flows = [
        {
            "at": "2026-12-18T11:00:00Z",
            "type": "in",
            "item_id": "new",
            "market_hash_name": NAME_NEW,
            "quantity": 1,
            "price_cents": 30000,
        }
    ]
    bench = _flat_bench(
        "2026-12-17T12:00:00Z",
        "2026-12-18T12:00:00Z",
        "2026-12-19T12:00:00Z",
    )
    result = flow_adjusted_series(snapshots, flows, bench, range_key="1d")
    ats = [pt["at"] for pt in result["series"]]
    assert "2026-12-17T12:00:00Z" not in ats
    assert ats[0] == "2026-12-18T12:00:00Z"
    assert result["series"][0]["portfolio_return"] == pytest.approx(0.0)
    assert result["total_portfolio_return"] == pytest.approx(0.05)
    assert result["inflow_cents"] == 0
    assert result["market_change_cents"] == 6500

    one = flow_adjusted_series([_snap(T2, 100000)], [], _flat_bench(T2), range_key="1d")
    assert len(one["series"]) == 1
    assert one["series"][0]["portfolio_return"] == pytest.approx(0.0)
    assert one["total_portfolio_return"] == pytest.approx(0.0)


def test_benchmark_does_not_borrow_future_index():
    snapshots = [_snap(T0, 100000), _snap(T1, 105000), _snap(T2, 105000)]
    bench = [
        {"at": T1, "index": 1000},
        {"at": T2, "index": 1000},
    ]
    result = flow_adjusted_series(snapshots, [], bench, range_key="all")
    assert result["series"][0]["benchmark_return"] is None
    assert result["gaps"] is True
    later = [pt for pt in result["series"] if pt["at"] == T1][0]
    assert later["benchmark_return"] == pytest.approx(0.0)
    assert result["series"][-1]["benchmark_return"] == pytest.approx(0.0)
    assert result["series"][-1]["portfolio_return"] == pytest.approx(0.05)


def test_left_snapshot_price_used_when_flow_price_missing():
    snapshots = [
        _snap(
            T0,
            100000,
            [{"item_id": "a", "market_hash_name": NAME_A, "quantity": 2, "price_cents": 50000}],
        ),
        _snap(
            T1,
            50000,
            [{"item_id": "a", "market_hash_name": NAME_A, "quantity": 1, "price_cents": 50000}],
        ),
    ]
    flows = [
        {
            "at": "2026-12-18T06:00:00Z",
            "type": "out",
            "item_id": "a",
            "market_hash_name": NAME_A,
            "quantity": 1,
            "price_cents": None,
        }
    ]
    result = flow_adjusted_series(snapshots, flows, _flat_bench(T0, T1), range_key="all")
    assert result["outflow_cents"] == 50000
    assert result["market_change_cents"] == 0
    assert result["total_portfolio_return"] == pytest.approx(0.0)
    assert "flow_without_price" not in result["reasons"]
