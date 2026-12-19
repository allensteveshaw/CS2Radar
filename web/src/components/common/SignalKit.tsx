import { ItemLabel } from '../common/ItemLabel';
import { Link } from 'react-router-dom';
import type { SignalEvidence } from '../../api/types';
import {
  DIRECTION_LABELS,
  RELATION_LABELS,
  SIGNAL_TYPE_LABELS,
  fmtTime,
  trendClass,
} from '../../lib/format';

export function directionTone(d: string): string {
  if (d === 'trim' || d === 'sell' || d === 'avoid_default') return 'warn';
  if (d === 'hold' || d === 'accumulate' || d === 'buy') return 'accent';
  return '';
}

export function DirectionBadge({ direction }: { direction: string }) {
  return <span className={`badge ${directionTone(direction)}`}>{DIRECTION_LABELS[direction] ?? direction}</span>;
}

export function SignalTypeLabel({ type }: { type: string }) {
  return <span className="small dim">{SIGNAL_TYPE_LABELS[type] ?? type}</span>;
}

/** 信号证据完整视图（列表卡片与详情共用）。compact=true 时隐藏部分字段（用于总览/列表）。 */
export function SignalEvidenceView({ s, compact = false }: { s: SignalEvidence; compact?: boolean }) {
  const entries = Object.entries(s.metrics ?? {});
  const sources = Object.entries(s.source_times ?? {});
  return (
    <div className="grid" style={{ gap: 6 }}>
      <div className="row wrap" style={{ gap: 6 }}>
        <DirectionBadge direction={s.direction} />
        <SignalTypeLabel type={s.signal_type} />
        <span className="badge">{RELATION_LABELS[s.holdings_relation] ?? s.holdings_relation}</span>
        {s.degraded ? <span className="badge warn">已降级</span> : null}
        <span className="badge" title="置信度">
          置信 {s.confidence === 'high' ? '高' : s.confidence === 'medium' ? '中' : '低'}
        </span>
      </div>
      <div>
        <span className="dim">触发依据：</span>
        {s.trigger_text}
      </div>
      {entries.length > 0 ? (
        <div className="row wrap small" style={{ gap: '4px 12px' }}>
          {entries.map(([k, v]) => (
            <span key={k} className="mono">
              <span className="muted">{k}=</span>
              {v === null || v === undefined ? '—' : typeof v === 'number' ? String(Number(v.toFixed(6))) : v}
            </span>
          ))}
        </div>
      ) : null}
      {!compact ? (
        <>
          <div className="small">
            <span className="dim">相反证据：</span>
            {s.counter_evidence?.length ? s.counter_evidence.join('；') : '无记录'}
          </div>
          <div className="small">
            <span className="dim">关键风险：</span>
            {s.risks?.length ? s.risks.join('；') : '未列出'}
          </div>
          <div className="small">
            <span className="dim">失效条件：</span>
            {s.invalidation || '—'}
          </div>
          <div className="small">
            <span className="dim">下一次复核：</span>
            {s.next_review || '—'}
          </div>
        </>
      ) : null}
      <div className="row wrap small muted" style={{ gap: '2px 12px' }}>
        <span>样本 {s.sample_size}</span>
        <span>规则 {s.rule_version}</span>
        {sources.map(([k, v]) => (
          <span key={k}>
            {k}时间 {v ? fmtTime(v) : '—'}
          </span>
        ))}
        <span>生成 {fmtTime(s.as_of)}</span>
        {s.degraded && s.degrade_reasons?.length ? (
          <span className="up">降级原因：{s.degrade_reasons.join('、')}</span>
        ) : null}
      </div>
    </div>
  );
}

export function SignalRowLink({ s, href }: { s: SignalEvidence; href?: string }) {
  const to = href ?? (s.id ? `/signals?id=${encodeURIComponent(s.id)}` : `/signals`);
  return (
    <Link to={to} className="row" style={{ color: 'inherit', flex: 1, minWidth: 0 }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div className="row wrap" style={{ gap: 6 }}>
          <DirectionBadge direction={s.direction} />
          <span className="ellipsis" style={{ fontWeight: 600 }}>
            <ItemLabel name={s.subject} compact />
          </span>
          <SignalTypeLabel type={s.signal_type} />
          {s.degraded ? <span className="badge warn">降级</span> : null}
        </div>
        <div className="small dim ellipsis" style={{ marginTop: 2 }}>
          {s.trigger_text}
        </div>
      </div>
    </Link>
  );
}

export function signalToneClass(direction: string | null | undefined): string {
  return trendClass(direction === 'trim' || direction === 'sell' ? -1 : direction === 'hold' || direction === 'accumulate' || direction === 'buy' ? 1 : 0);
}
