import { ItemLabel } from '../components/common/ItemLabel';
import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { apiGet, apiPost, ApiError, errorMessage } from '../api/client';
import type { SignalEvidence } from '../api/types';
import {
  DirectionBadge,
  SignalEvidenceView,
  SignalRowLink,
  SignalTypeLabel,
} from '../components/common/SignalKit';
import { Drawer, EmptyState, ErrorBox, Loading, Seg, useApi, useToast } from '../components/common/Ui';
import { DemoNote, asSignal, qs } from '../components/market/shared';
import { DIRECTION_LABELS, SIGNAL_TYPE_LABELS, fmtTime } from '../lib/format';

interface SignalListItem extends SignalEvidence {
  id: string;
  is_current?: boolean;
  first_seen_at?: string | null;
  last_seen_at?: string | null;
  direction_summary?: string;
}

interface SignalsView {
  items: SignalListItem[];
  total?: number;
  demo?: boolean;
}

interface ReplayRow {
  as_of?: string | null;
  subject?: string | null;
  signal_type?: string | null;
  direction?: string | null;
  trigger_text?: string | null;
  rule_version?: string | null;
  degraded?: boolean;
}

interface ReplayResult {
  rows?: ReplayRow[];
  rule_version?: string | null;
  as_of?: string | null;
  sample_size?: number | null;
  note?: string | null;
  demo?: boolean;
}

const TYPE_OPTIONS = [
  { value: '', label: '全部类型' },
  ...Object.entries(SIGNAL_TYPE_LABELS).map(([value, label]) => ({ value, label })),
];

const DIRECTION_OPTIONS = [
  { value: '', label: '全部方向' },
  ...(['observe', 'hold', 'accumulate', 'trim', 'sell', 'buy', 'avoid_default'] as const).map((value) => ({
    value,
    label: DIRECTION_LABELS[value] ?? value,
  })),
];

export default function SignalsPage() {
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const selectedId = params.get('id');
  const [type, setType] = useState('');
  const [direction, setDirection] = useState('');
  const [includeHistory, setIncludeHistory] = useState<'0' | '1'>('0');
  const [replay, setReplay] = useState<ReplayResult | null>(null);
  const [replaying, setReplaying] = useState(false);
  const [detail, setDetail] = useState<SignalEvidence | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  const listPath = useMemo(
    () =>
      `/signals${qs({
        type: type || undefined,
        direction: direction || undefined,
        include_history: includeHistory === '1' ? 1 : undefined,
        limit: 200,
      })}`,
    [type, direction, includeHistory],
  );

  const { data, loading, error, reload } = useApi<SignalsView>(listPath);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      setDetailError(null);
      setDetailLoading(false);
      return;
    }
    let cancelled = false;
    setDetail(null);
    setDetailError(null);
    setDetailLoading(true);
    void (async () => {
      try {
        const raw = await apiGet<SignalListItem>(`/signals/${encodeURIComponent(selectedId)}`);
        if (cancelled) return;
        const parsed = asSignal(raw);
        if (!parsed) {
          setDetailError('信号已过期或不存在');
        } else {
          setDetail({ ...parsed, id: raw.id ?? selectedId });
        }
      } catch (e) {
        if (cancelled) return;
        if (e instanceof ApiError && e.status === 404) {
          setDetailError('信号已过期或不存在');
        } else {
          setDetailError(errorMessage(e));
        }
      } finally {
        if (!cancelled) setDetailLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [selectedId]);

  const openDetail = (id: string) => {
    const next = new URLSearchParams(params);
    next.set('id', id);
    setParams(next);
  };

  const closeDetail = () => {
    const next = new URLSearchParams(params);
    next.delete('id');
    setParams(next, { replace: true });
  };

  const runReplay = async () => {
    setReplaying(true);
    try {
      const res = await apiPost<ReplayResult>('/signals/replay', {});
      setReplay(res);
      toast('回放完成（仅使用本地历史）', 'ok');
    } catch (e) {
      toast(errorMessage(e), 'err');
    } finally {
      setReplaying(false);
    }
  };

  if (loading && !data) return <Loading text="加载信号中…" />;

  const items = data?.items ?? [];

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>信号</h1>
          <div className="sub">四类规则证据、降级说明与时间回放</div>
        </div>
        <button className="btn sm" type="button" onClick={() => void reload()}>
          刷新
        </button>
      </div>

      <ErrorBox message={error} onRetry={reload} />
      <DemoNote demo={data?.demo} />

      <div className="panel" style={{ marginBottom: 12 }}>
        <div className="row wrap" style={{ alignItems: 'flex-end' }}>
          <div className="field" style={{ width: 180 }}>
            <label htmlFor="sig-type">类型</label>
            <select id="sig-type" className="select" value={type} onChange={(e) => setType(e.target.value)}>
              {TYPE_OPTIONS.map((o) => (
                <option key={o.label} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </div>
          <div className="field" style={{ width: 160 }}>
            <label htmlFor="sig-dir">方向</label>
            <select id="sig-dir" className="select" value={direction} onChange={(e) => setDirection(e.target.value)}>
              {DIRECTION_OPTIONS.map((o) => (
                <option key={o.value || 'all'} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </div>
          <Seg
            value={includeHistory}
            options={[
              { value: '0', label: '仅当前' },
              { value: '1', label: '包含历史' },
            ]}
            onChange={setIncludeHistory}
          />
        </div>
      </div>

      {items.length === 0 && !error ? (
        <EmptyState
          title="暂无信号"
          action={
            <div className="row wrap" style={{ justifyContent: 'center' }}>
              <Link className="btn sm" to="/settings">
                前往设置
              </Link>
              <Link className="btn sm" to="/discover">
                查看发现
              </Link>
            </div>
          }
        >
          暂无信号：需 ≥20 根日线历史、大盘对齐与有效报价；可进入演示模式查看。无充分依据时不给出机会。
        </EmptyState>
      ) : null}

      {items.length > 0 ? (
        <div className="grid" style={{ gap: 8, marginBottom: 16 }}>
          {items.map((s) => (
            <div className="panel" key={s.id}>
              <div className="row wrap" style={{ gap: 8, alignItems: 'flex-start' }}>
                <SignalRowLink s={s} href={`/signals?id=${encodeURIComponent(s.id)}`} />
                <div className="row wrap">
                  {s.is_current === false ? <span className="badge">历史</span> : <span className="badge accent">当前</span>}
                  <button className="btn sm" type="button" onClick={() => openDetail(s.id)}>
                    详情
                  </button>
                </div>
              </div>
              <div className="row wrap small muted" style={{ marginTop: 6, gap: 10 }}>
                <DirectionBadge direction={s.direction} />
                <SignalTypeLabel type={s.signal_type} />
                <span>生成 {fmtTime(s.as_of)}</span>
                {s.last_seen_at ? <span>最近见到 {fmtTime(s.last_seen_at)}</span> : null}
              </div>
            </div>
          ))}
        </div>
      ) : null}

      <div className="panel">
        <div className="panel-title">
          <span>回放</span>
          <button className="btn sm primary" type="button" disabled={replaying} onClick={() => void runReplay()}>
            {replaying ? '回放中…' : '运行回放'}
          </button>
        </div>
        <div className="notice" style={{ marginBottom: 10 }}>
          每一步只使用该时点及之前的数据，禁止未来函数。回放为纯函数本地历史，不调用外部接口。
        </div>
        {replay ? (
          <>
            <dl className="kv" style={{ marginBottom: 10 }}>
              <dt>规则版本</dt>
              <dd>{replay.rule_version || '—'}</dd>
              <dt>样本量</dt>
              <dd>{replay.sample_size ?? '—'}</dd>
              <dt>回放时点</dt>
              <dd>{fmtTime(replay.as_of)}</dd>
              <dt>说明</dt>
              <dd>{replay.note || '—'}</dd>
            </dl>
            {(replay.rows ?? []).length === 0 ? (
              <div className="muted">本次回放没有产生信号行。本地历史不足时不会补造数据。</div>
            ) : (
              <div className="table-wrap">
                <table className="data">
                  <thead>
                    <tr>
                      <th>时点</th>
                      <th>对象</th>
                      <th>类型</th>
                      <th>方向</th>
                      <th>触发依据</th>
                      <th>降级</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(replay.rows ?? []).map((r, i) => (
                      <tr key={`${r.as_of}-${r.subject}-${i}`}>
                        <td className="nowrap">{fmtTime(r.as_of)}</td>
                        <td className="ellipsis" title={r.subject ?? ''}>
                          {r.subject ? <ItemLabel name={r.subject} compact /> : '—'}
                        </td>
                        <td>{r.signal_type ? SIGNAL_TYPE_LABELS[r.signal_type] ?? r.signal_type : '—'}</td>
                        <td>{r.direction ? <DirectionBadge direction={r.direction} /> : '—'}</td>
                        <td className="small">{r.trigger_text || '—'}</td>
                        <td>{r.degraded ? <span className="badge warn">已降级</span> : '否'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        ) : (
          <div className="muted">点击「运行回放」后展示规则版本、样本量与逐步结果。</div>
        )}
      </div>

      {selectedId ? (
        <Drawer onClose={closeDetail}>
          {detailLoading && !detail ? <Loading text="加载信号详情…" /> : null}
          {detailError && !detail ? (
            <EmptyState title="信号已过期或不存在">{detailError}</EmptyState>
          ) : null}
          {detail ? (
            <div>
              <h2 style={{ fontSize: 16, marginBottom: 8 }}><ItemLabel name={detail.subject} detail /></h2>
              {detail.degraded ? (
                <div className="notice warn" style={{ marginBottom: 10 }}>
                  数据陈旧/样本不足：已降级为观察，不构成强建议。
                  {detail.degrade_reasons?.length ? ` 原因：${detail.degrade_reasons.join('、')}` : ''}
                </div>
              ) : null}
              <SignalEvidenceView s={detail} compact={false} />
            </div>
          ) : null}
        </Drawer>
      ) : null}
    </div>
  );
}
