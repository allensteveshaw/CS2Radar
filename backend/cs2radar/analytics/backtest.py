"""信号时间回放：每个时点只暴露当时可见数据。"""

from __future__ import annotations

from typing import Any, Callable

from cs2radar.analytics.signals import merge_params, params_version
from cs2radar.analytics.valuation import parse_iso


class ReplayClock:
    """按 as_of 截断序列，禁止看到未来点。"""

    def __init__(self, as_of: str):
        self.as_of = as_of
        self._as_of_dt = parse_iso(as_of)

    def visible(self, series: list[dict], *, time_key: str = "time") -> list[dict]:
        if self._as_of_dt is None:
            return []
        out = []
        for row in series or []:
            raw = row.get(time_key) or row.get("at") or row.get("time")
            ts = parse_iso(None if raw is None else str(raw))
            if ts is not None and ts <= self._as_of_dt:
                out.append(row)
        return out


def _row_time(row: dict) -> str | None:
    value = row.get("time") or row.get("at")
    return None if value is None else str(value)


def replay(
    signal_fn: Callable[..., Any],
    series: list[dict],
    *,
    as_of: str,
    step: int = 1,
    params: dict | None = None,
    **kwargs: Any,
) -> dict:
    clock = ReplayClock(as_of)
    visible = clock.visible(series)
    visible = sorted(
        visible,
        key=lambda r: parse_iso(_row_time(r)) or parse_iso(as_of),
    )
    cfg = merge_params(params)
    rows: list[dict] = []
    stride = max(1, int(step))
    subject = kwargs.pop("subject", kwargs.get("market_hash_name", "replay"))
    relation = kwargs.pop("relation", kwargs.get("holdings_relation", "discovered"))
    for idx in range(0, len(visible), stride):
        point = visible[idx]
        now = _row_time(point) or as_of
        truncated = ReplayClock(now).visible(visible)
        try:
            signal = signal_fn(
                truncated,
                subject=subject,
                relation=relation,
                now=now,
                params=cfg,
                **kwargs,
            )
        except TypeError:
            signal = signal_fn(truncated, now=now, params=cfg, **kwargs)
        rows.append({"at": now, "signal": signal, "sample_size": len(truncated)})
    return {
        "rows": rows,
        "rule_version": params_version(cfg),
        "as_of": as_of,
        "sample_size": len(visible),
    }
