"""Daily report (北京时间 20:00): rules digest always available; AI optional and only latest missed report is filled.

Idempotent per business date. Without key / disabled / over budget / timeout / non-compliant → rules report + copyable summary.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from ..clock import Clock, cn_timestamp_to_utc, parse_iso, to_iso
from ..ai.deepseek import call_with_budget


def redact_metrics(summary: dict[str, Any]) -> dict[str, Any]:
    """Whitelist only desensitized aggregate metrics (no accounts, asset ids, full inventory, keys)."""
    keep_top = ["business_date", "as_of", "freshness", "holdings", "valuation", "quick_sale", "today", "index", "signals", "positions_count"]
    out: dict[str, Any] = {}
    for k in keep_top:
        if k in summary:
            out[k] = summary[k]
    if "signals" in out and isinstance(out["signals"], list):
        out["signals"] = [
            {kk: s.get(kk) for kk in ("signal_type", "direction", "subject", "trigger_text", "risks", "counter_evidence", "degraded", "confidence", "rule_version")}
            for s in out["signals"][:8]
            if isinstance(s, dict)
        ]
    # drop any accidental identity/secret fields recursively (nested dicts included)
    banned = {"account", "steam_id", "asset_id", "item_id", "api_key", "apikey", "token", "authorization",
              "password", "secret", "cookie", "session", "prompt", "raw"}

    def _clean(v: Any) -> Any:
        if isinstance(v, dict):
            return {str(k): _clean(val) for k, val in v.items() if str(k).lower() not in banned and not str(k).lower().endswith("_key")}
        if isinstance(v, list):
            return [_clean(x) for x in v[:50]]
        if isinstance(v, str):
            return v[:400]
        if isinstance(v, (int, float, bool)) or v is None:
            return v
        return str(v)[:200]

    return _clean(out)


def build_rules_digest(summary: dict[str, Any]) -> str:
    from ..libfmt import money_or_unknown, pct_or_unknown

    h = summary.get("holdings", {}) or {}
    v = (summary.get("valuation", {}) or {}).get("median", {}) or {}
    q = summary.get("quick_sale", {}) or {}
    t = summary.get("today", {}) or {}
    idx = summary.get("index", {}) or {}
    lines = [f"【CS2Radar 规则日报】{summary.get('business_date', '')}（北京时间）", ""]
    lines.append(f"一、持仓概览：{h.get('count', 0)} 项 / {h.get('quantity', 0)} 件")
    lines.append(f"- 综合市值（中位数）：{money_or_unknown(v.get('value_cents'))}；覆盖 {h.get('priced_quantity', 0)}/{h.get('quantity', 0)} 件")
    lines.append(f"- 快速变现（可确认部分）：{money_or_unknown(q.get('total_cents'))}；可确认 {q.get('known_quantity', 0)} 件，受限/未知 {q.get('restricted_quantity', 0)} 件")
    lines.append(f"- 已知成本部分浮盈：{money_or_unknown(h.get('cost_known_cents'))}；成本覆盖率 {pct_or_unknown(h.get('cost_coverage'))}")
    lines.append(f"- 跟踪涨跌（相对首次有效报价）：{money_or_unknown(h.get('tracking_pnl_cents'))}；基准覆盖 {pct_or_unknown(h.get('tracking_base_coverage'))}")
    lines.append("")
    lines.append(f"二、今日行情：行情损益 {money_or_unknown(t.get('market_change_cents'))}，行情收益 {pct_or_unknown(t.get('market_return'))}；"
                 f"入库 {money_or_unknown(t.get('inflow_cents'))}，移出 {money_or_unknown(t.get('outflow_cents'))}")
    lines.append(f"- 大盘：{idx.get('value', '—')}，涨跌 {pct_or_unknown(idx.get('change_pct'))}；相对强弱 {pct_or_unknown(t.get('excess_return'))}")
    reasons = t.get("reasons") or []
    if reasons:
        lines.append(f"- 不可算原因：{', '.join(str(r) for r in reasons)}")
    lines.append("")
    lines.append("三、最值得复核的信号：")
    sigs = summary.get("signals") or []
    if not sigs:
        lines.append("- 暂无可复核信号（无充分依据时不给机会）")
    for s in sigs[:6]:
        lines.append(f"- [{s.get('direction')}] {s.get('subject')}（{s.get('signal_type')}）：{s.get('trigger_text')}"
                     f"{' [已降级]' if s.get('degraded') else ''}")
        if s.get("risks"):
            lines.append(f"  风险：{'；'.join(s['risks'])}")
    lines.append("")
    fr = summary.get("freshness") or {}
    lines.append(f"数据状态：{fr.get('status', '—')}；最近报价 {fr.get('quote_latest_at') or '—'}；上次成功同步 {fr.get('last_sync_at') or '—'}")
    lines.append("说明：仅供本人复核，不构成交易指令或收益保证。")
    return "\n".join(lines)


class DigestService:
    def __init__(self, conn_factory, clock: Clock, budget_factory=None, ai_caller=None):
        self.conn_factory = conn_factory
        self.clock = clock
        self.budget_factory = budget_factory  # callable -> AIBudget
        self.ai_caller = ai_caller or call_with_budget

    def _conn(self):
        c = self.conn_factory
        return c.conn if hasattr(c, "conn") else c

    def _report_row(self, business_date: str, kind: str = "daily") -> dict[str, Any] | None:
        conn = self._conn()
        row = conn.execute(
            "SELECT id, business_date, kind, mode, content, summary_json, created_at FROM reports WHERE business_date=? AND kind=?",
            (business_date, kind),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["summary"] = json.loads(d.pop("summary_json") or "null")
        except Exception:
            d["summary"] = None
        return d

    def list_reports(self, limit: int = 30) -> list[dict[str, Any]]:
        conn = self._conn()
        rows = conn.execute(
            "SELECT id, business_date, kind, mode, content, created_at FROM reports ORDER BY business_date DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_report(self, business_date: str) -> dict[str, Any] | None:
        return self._report_row(business_date)

    def generate(self, summary: dict[str, Any], business_date: str, *, allow_ai: bool = True, request_id: str | None = None) -> dict[str, Any]:
        """Create rules report (or AI if enabled and budget permits). Idempotent per business_date."""
        conn = self._conn()
        existing = self._report_row(business_date)
        if existing is not None:
            existing["replayed"] = True
            return existing
        safe = redact_metrics(summary)
        rules_text = build_rules_digest({**safe, "business_date": business_date,
                                         "positions_count": len(summary.get("positions") or []) if isinstance(summary.get("positions"), list) else summary.get("positions_count")})
        prompt = (
            "以下是脱敏量化摘要（JSON），请用不超过300字解释今日持仓与市场变化、最值得复核的信号、风险与下一步复核。"
            "不得编造未给出的数据，不得给出下单指令：\n" + json.dumps(safe, ensure_ascii=False)[:6000]
        )
        mode = "rules"
        content = rules_text
        ai_note = ""
        if allow_ai and self.budget_factory is not None:
            budget = self.budget_factory()
            res = self.ai_caller(
                budget,
                kind="digest",
                prompt=prompt,
                fallback_rules=rules_text,
                dedupe_key=f"digest:{business_date}",
                request_id=request_id or f"digest_{business_date}",
            )
            if res.ok:
                mode = "ai"
                content = res.content + "\n\n——规则版完整日报——\n" + rules_text
                ai_note = res.note
            else:
                ai_note = res.note
        rid = "rpt_" + business_date
        now = self.clock.now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO reports(id, business_date, kind, mode, content, summary_json, created_at) VALUES (?,?,?,?,?,?,?)",
            (rid, business_date, "daily", mode, content, json.dumps(safe, ensure_ascii=False), now),
        )
        row = self._report_row(business_date) or {"id": rid, "business_date": business_date, "kind": "daily", "mode": mode,
                                                   "content": content, "summary": safe, "created_at": now}
        row["replayed"] = False
        row["copyable_summary"] = rules_text
        row["ai_note"] = ai_note
        return row

    def maybe_generate_scheduled(self, summary_provider, *, now_iso: str | None = None) -> dict[str, Any] | None:
        """At/after 20:00 Asia/Shanghai, generate only the latest business date's report once."""
        now = parse_iso(now_iso) if now_iso else self.clock.now_utc()
        day = self.clock.business_date(to_iso(now))
        due = cn_timestamp_to_utc(day)
        if now < due:
            return None
        if self._report_row(day) is not None:
            return None
        summary = summary_provider()
        # A scheduled report never spends the user's API budget without a click.
        return self.generate(summary, day, allow_ai=False)
