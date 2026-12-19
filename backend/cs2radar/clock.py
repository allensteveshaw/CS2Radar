"""Clock abstraction: UTC storage, Asia/Shanghai business dates (UTC+8, no tzdata)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Callable

UTC = timezone.utc
CN_TZ = timezone(timedelta(hours=8))


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(s: str) -> datetime:
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class Clock:
    """Wall clock. Tests subclass or monkeypatch now_utc()."""

    def now_utc(self) -> datetime:
        return datetime.now(UTC)

    def now_iso(self) -> str:
        return to_iso(self.now_utc())

    def now_cn(self) -> datetime:
        return self.now_utc().astimezone(CN_TZ)

    def today_cn(self) -> str:
        return self.now_cn().strftime("%Y-%m-%d")

    def business_date(self, iso_utc: str) -> str:
        return parse_iso(iso_utc).astimezone(CN_TZ).strftime("%Y-%m-%d")


class FixedClock(Clock):
    def __init__(self, iso: str):
        self._dt = parse_iso(iso)

    def set(self, iso: str | datetime) -> None:
        self._dt = parse_iso(iso) if isinstance(iso, str) else iso.astimezone(UTC)

    def advance(self, **kw) -> None:
        self._dt = self._dt + timedelta(**kw)

    def now_utc(self) -> datetime:
        return self._dt


def cn_day_start_utc(d: str | date) -> datetime:
    if isinstance(d, str):
        y, m, dd = (int(x) for x in d.split("-"))
        d = date(y, m, dd)
    local = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=CN_TZ)
    return local.astimezone(UTC)


def cn_timestamp_to_utc(ts: float) -> datetime:
    """20:00 Asia/Shanghai on the given business date as UTC."""
    if isinstance(ts, str):
        y, m, dd = (int(x) for x in ts.split("-"))
        d = date(y, m, dd)
    else:
        d = ts
    local = datetime(d.year, d.month, d.day, 20, 0, 0, tzinfo=CN_TZ)
    return local.astimezone(UTC)


__all__ = [
    "Clock",
    "FixedClock",
    "UTC",
    "CN_TZ",
    "to_iso",
    "parse_iso",
    "cn_day_start_utc",
    "cn_timestamp_to_utc",
    "Callable",
]
