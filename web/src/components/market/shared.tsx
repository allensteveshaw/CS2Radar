import type { SignalEvidence } from '../../api/types';

export const COVERAGE_LABELS: Record<string, string> = {
  multi: '多平台',
  single: '单一来源',
  none: '无有效报价',
};

export function coverageLabel(coverage: string | null | undefined): string {
  if (!coverage) return COVERAGE_LABELS.none;
  return COVERAGE_LABELS[coverage] ?? coverage;
}

const DIRECTION_RANK: Record<string, number> = {
  sell: 70,
  avoid_default: 65,
  trim: 60,
  accumulate: 50,
  buy: 50,
  hold: 40,
  observe: 10,
};

export function highestDirection(signals: Array<{ direction?: string; direction_summary?: string }> | null | undefined): string | null {
  if (!signals || signals.length === 0) return null;
  let best: string | null = null;
  let bestRank = -1;
  for (const s of signals) {
    const d = String(s.direction_summary || s.direction || '');
    if (!d) continue;
    const rank = DIRECTION_RANK[d] ?? 0;
    if (rank > bestRank) {
      bestRank = rank;
      best = d;
    }
  }
  return best;
}

export function asSignal(raw: unknown): SignalEvidence | null {
  if (!raw || typeof raw !== 'object') return null;
  const s = raw as Partial<SignalEvidence>;
  if (!s.signal_type || !s.subject) return null;
  return {
    id: s.id,
    signal_type: s.signal_type,
    direction: s.direction ?? 'observe',
    subject: s.subject,
    holdings_relation: s.holdings_relation ?? 'discovered',
    trigger_text: s.trigger_text ?? '',
    metrics: s.metrics ?? {},
    counter_evidence: s.counter_evidence ?? [],
    sample_size: typeof s.sample_size === 'number' ? s.sample_size : 0,
    source_times: s.source_times ?? {},
    risks: s.risks ?? [],
    invalidation: s.invalidation ?? '',
    next_review: s.next_review ?? '',
    rule_version: s.rule_version ?? '',
    confidence: s.confidence ?? 'low',
    degraded: Boolean(s.degraded),
    degrade_reasons: s.degrade_reasons ?? [],
    as_of: s.as_of ?? '',
  };
}

export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === null || v === undefined || v === '' || v === false) continue;
    sp.set(k, String(v === true ? '1' : v));
  }
  const s = sp.toString();
  return s ? `?${s}` : '';
}

export function DemoNote({ demo }: { demo?: boolean }) {
  if (!demo) return null;
  return (
    <div className="notice warn" style={{ marginBottom: 10 }}>
      当前为演示模式，以下为模拟数据，不代表实时行情。
    </div>
  );
}
