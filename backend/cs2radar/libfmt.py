"""Small formatting helpers shared by backend text builders."""
from __future__ import annotations


def money_or_unknown(cents) -> str:
    if cents is None:
        return "暂无数据"
    try:
        c = int(cents)
    except Exception:
        return str(cents)
    sign = "-" if c < 0 else ""
    a = abs(c)
    return f"{sign}¥{a // 100:,}.{a % 100:02d}"


def pct_or_unknown(v, digits: int = 2) -> str:
    if v is None:
        return "不可算"
    try:
        x = float(v) * 100
    except Exception:
        return str(v)
    return f"{x:+.{digits}f}%"
