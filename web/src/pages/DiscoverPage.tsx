import { ItemLabel } from '../components/common/ItemLabel';
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiPost, errorMessage } from '../api/client';
import type { SignalEvidence, Valuation } from '../api/types';
import { DirectionBadge, SignalEvidenceView } from '../components/common/SignalKit';
import { Drawer, EmptyState, ErrorBox, Loading, useApi, useDebounced, useToast } from '../components/common/Ui';
import { DemoNote, asSignal, coverageLabel, highestDirection, qs } from '../components/market/shared';
import {
  PLATFORM_NAMES,
  fmtMoney,
  fmtSignedPct,
  fmtTime,
  reasonLabel,
} from '../lib/format';

interface DiscoverItem {
  market_hash_name: string;
  category?: string | null;
  valuation: Valuation | null;
  signals?: SignalEvidence[];
  spread?: number | null;
  has_quotes?: boolean;
  fee_known?: boolean;
}

interface DiscoverView {
  total?: number;
  covered?: number;
  items: DiscoverItem[];
  catalog_total?: number;
  as_of?: string | null;
  note?: string | null;
  demo?: boolean;
}

const CATEGORIES: { value: string; label: string }[] = [
  { value: '', label: '全部' },
  { value: '匕首', label: '匕首' },
  { value: 'AK-47', label: 'AK-47' },
  { value: 'M4', label: 'M4' },
  { value: 'AWP', label: 'AWP' },
  { value: '手枪', label: '手枪' },
  { value: '手套', label: '手套' },
  { value: '贴纸/挂件', label: '贴纸或挂件' },
  { value: '其他武器皮肤', label: '其他武器皮肤' },
  { value: '其他', label: '其他' },
];

const COVERAGE_OPTIONS: { value: string; label: string }[] = [
  { value: '', label: '全部' },
  { value: 'multi', label: '多来源' },
  { value: 'any', label: '任意有效' },
];

export default function DiscoverPage() {
  const toast = useToast();
  const [budget, setBudget] = useState('');
  const [category, setCategory] = useState('');
  const [minCoverage, setMinCoverage] = useState('');
  const [spreadOnly, setSpreadOnly] = useState(false);
  const [hasPrice, setHasPrice] = useState(false);
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(20);
  const [detail, setDetail] = useState<DiscoverItem | null>(null);
  const [joining, setJoining] = useState(false);
  const budgetDebounced = useDebounced(budget, 300);

  useEffect(() => {
    setOffset(0);
  }, [budgetDebounced, category, minCoverage, spreadOnly, hasPrice, limit]);

  const path = useMemo(() => {
    const budgetNum = budgetDebounced.trim();
    return `/discover${qs({
      budget_max_cny: budgetNum || undefined,
      category: category || undefined,
      min_coverage: minCoverage || undefined,
      spread: spreadOnly ? 1 : undefined,
      has_price: hasPrice ? 1 : undefined,
      offset,
      limit,
    })}`;
  }, [budgetDebounced, category, minCoverage, spreadOnly, hasPrice, offset, limit]);

  const { data, loading, error, reload } = useApi<DiscoverView>(path);

  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const pageEnd = Math.min(offset + limit, total);
  const canPrev = offset > 0;
  const canNext = offset + limit < total;

  const joinWatch = async (name: string) => {
    setJoining(true);
    try {
      await apiPost('/watchlist', { market_hash_name: name, target_price_cny: null });
      toast('已加入自选', 'ok');
    } catch (e) {
      toast(errorMessage(e), 'err');
    } finally {
      setJoining(false);
    }
  };

  const startDemo = async () => {
    if (!window.confirm('进入演示模式：将切换到独立演示库并加载模拟数据（不代表实时行情），正式库不受影响。继续？')) return;
    try {
      await apiPost('/demo/start', {});
      toast('已进入演示模式（模拟数据）', 'ok');
      window.location.reload();
    } catch (e) {
      toast(errorMessage(e), 'err');
    }
  };

  if (loading && !data) return <Loading text="加载发现候选中…" />;

  const v = detail?.valuation ?? null;
  const quotes = v?.platform_quotes ?? [];
  const detailSignals = (detail?.signals ?? []).map(asSignal).filter((s): s is SignalEvidence => s !== null);

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>发现</h1>
          <div className="sub">从真实名录跨品类轮扫，默认无价格门槛</div>
        </div>
        <button className="btn sm" type="button" onClick={() => void reload()}>
          刷新
        </button>
      </div>

      <ErrorBox message={error} onRetry={reload} />
      <DemoNote demo={data?.demo} />

      <div className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-title">筛选</div>
        <div className="row wrap" style={{ alignItems: 'flex-end' }}>
          <div className="field" style={{ width: 140 }}>
            <label htmlFor="disc-budget">预算上限（元）</label>
            <input
              id="disc-budget"
              className="input"
              type="number"
              min={0}
              step="0.01"
              value={budget}
              onChange={(e) => setBudget(e.target.value)}
              placeholder="不限"
            />
          </div>
          <div className="field" style={{ width: 160 }}>
            <label htmlFor="disc-cat">品类</label>
            <select id="disc-cat" className="select" value={category} onChange={(e) => setCategory(e.target.value)}>
              {CATEGORIES.map((c) => (
                <option key={c.label} value={c.value}>
                  {c.label}
                </option>
              ))}
            </select>
          </div>
          <div className="field" style={{ width: 140 }}>
            <label htmlFor="disc-cov">最低覆盖</label>
            <select id="disc-cov" className="select" value={minCoverage} onChange={(e) => setMinCoverage(e.target.value)}>
              {COVERAGE_OPTIONS.map((c) => (
                <option key={c.label} value={c.value}>
                  {c.label}
                </option>
              ))}
            </select>
          </div>
          <div className="field" style={{ width: 100 }}>
            <label htmlFor="disc-limit">每页</label>
            <select
              id="disc-limit"
              className="select"
              value={String(limit)}
              onChange={(e) => setLimit(Number(e.target.value) === 50 ? 50 : 20)}
            >
              <option value="20">20</option>
              <option value="50">50</option>
            </select>
          </div>
          <label className="row" style={{ gap: 6, height: 32 }}>
            <input type="checkbox" checked={spreadOnly} onChange={(e) => setSpreadOnly(e.target.checked)} />
            仅跨平台价差信号
          </label>
          <label className="row" style={{ gap: 6, height: 32 }}>
            <input type="checkbox" checked={hasPrice} onChange={(e) => setHasPrice(e.target.checked)} />
            仅有报价
          </label>
        </div>
      </div>

      {data ? (
        <div className="notice" style={{ marginBottom: 12 }}>
          筛选结果 {data.total ?? 0} 条 · 已覆盖报价 {data.covered ?? 0} · 名录候选 {data.catalog_total ?? 0}
          {data.as_of ? ` · 截至 ${fmtTime(data.as_of)}` : ''}
          {data.note ? `。${data.note}` : ''}
          {' '}
          受额度限制轮扫，并非全市场实时。无名录时请到
          <Link to="/settings"> 设置 </Link>
          配置密钥，或使用演示模式。
        </div>
      ) : null}

      {items.length === 0 && !error ? (
        <EmptyState
          title="暂无候选"
          action={
            <div className="row wrap" style={{ justifyContent: 'center' }}>
              <Link className="btn sm" to="/settings">
                前往设置
              </Link>
              <button className="btn sm" type="button" onClick={() => void startDemo()}>
                演示模式
              </button>
              <Link className="btn sm" to="/import">
                导入仓库
              </Link>
            </div>
          }
        >
          {data?.note || '尚未获取真实名录，或当前筛选无匹配项。配置 SteamDT 后刷新名录，或进入演示模式查看模拟数据。'}
        </EmptyState>
      ) : null}

      {items.length > 0 ? (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>名称</th>
                <th>品类</th>
                <th className="num">中位估值</th>
                <th>覆盖</th>
                <th className="num">快速变现</th>
                <th>信号</th>
                <th className="num">价差</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {items.map((it) => {
                const val = it.valuation;
                const dir = highestDirection(it.signals);
                const feeKnown = it.fee_known ?? val?.fee_known ?? false;
                return (
                  <tr key={it.market_hash_name}>
                    <td>
                      <div className="ellipsis" title={it.market_hash_name}>
                        <ItemLabel name={it.market_hash_name} compact />
                      </div>
                    </td>
                    <td>{it.category || '—'}</td>
                    <td className="num">
                      {val?.median_sell_price_cents == null ? '暂无报价' : fmtMoney(val.median_sell_price_cents)}
                    </td>
                    <td>
                      <span className={`badge ${val?.coverage === 'multi' ? 'accent' : val?.coverage === 'single' ? 'warn' : ''}`}>
                        {coverageLabel(val?.coverage)}
                      </span>
                    </td>
                    <td className="num">
                      {val?.quick_sale_total_cents == null ? '—' : fmtMoney(val.quick_sale_total_cents)}
                      {!feeKnown && val?.quick_sale_total_cents != null ? (
                        <span className="badge warn" style={{ marginLeft: 4 }}>
                          税前
                        </span>
                      ) : null}
                    </td>
                    <td>
                      <div className="row wrap" style={{ gap: 6 }}>
                        <span className="num">{it.signals?.length ?? 0}</span>
                        {dir ? <DirectionBadge direction={dir} /> : <span className="muted">无</span>}
                      </div>
                    </td>
                    <td className="num">{fmtSignedPct(it.spread ?? null)}</td>
                    <td>
                      <button className="btn sm" type="button" onClick={() => setDetail(it)}>
                        查看详情
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}

      {total > 0 ? (
        <div className="row wrap" style={{ marginTop: 10, justifyContent: 'space-between' }}>
          <span className="muted small">
            第 {total === 0 ? 0 : offset + 1}–{pageEnd} 条，共 {total} 条
          </span>
          <div className="row">
            <button className="btn sm" type="button" disabled={!canPrev} onClick={() => setOffset(Math.max(0, offset - limit))}>
              上一页
            </button>
            <button className="btn sm" type="button" disabled={!canNext} onClick={() => setOffset(offset + limit)}>
              下一页
            </button>
          </div>
        </div>
      ) : null}

      {detail ? (
        <Drawer onClose={() => setDetail(null)}>
          <h2 style={{ fontSize: 16, marginBottom: 8 }}><ItemLabel name={detail.market_hash_name} detail /></h2>
          <div className="row wrap" style={{ marginBottom: 10, gap: 6 }}>
            <span className="badge">{detail.category || '未分类'}</span>
            <span className="badge">{coverageLabel(v?.coverage)}</span>
            {v?.stale ? <span className="badge warn">报价陈旧</span> : null}
          </div>
          <dl className="kv" style={{ marginBottom: 12 }}>
            <dt>中位估值</dt>
            <dd>{v?.median_sell_price_cents == null ? '暂无报价' : fmtMoney(v.median_sell_price_cents)}</dd>
            <dt>快速变现</dt>
            <dd>
              {v?.quick_sale_total_cents == null ? '不可算' : fmtMoney(v.quick_sale_total_cents)}
              {v && !v.fee_known ? '（手续费未知，税前）' : ''}
            </dd>
            <dt>Steam 参考</dt>
            <dd>{v?.steam_sell_price_cents == null ? '—' : fmtMoney(v.steam_sell_price_cents)}</dd>
            <dt>估值时间</dt>
            <dd>{fmtTime(v?.as_of)}</dd>
          </dl>

          <div className="panel-title">平台报价</div>
          {quotes.length === 0 ? (
            <div className="muted" style={{ marginBottom: 12 }}>
              暂无平台报价明细。
            </div>
          ) : (
            <div className="table-wrap" style={{ marginBottom: 12 }}>
              <table className="data">
                <thead>
                  <tr>
                    <th>平台</th>
                    <th className="num">在售</th>
                    <th className="num">求购</th>
                    <th>计入中位</th>
                    <th>排除原因</th>
                    <th>更新时间</th>
                  </tr>
                </thead>
                <tbody>
                  {quotes.map((q, i) => (
                    <tr key={`${q.platform}-${i}`}>
                      <td>{PLATFORM_NAMES[q.platform] ?? q.raw_platform ?? q.platform}</td>
                      <td className="num">{fmtMoney(q.sell_price_cents)}</td>
                      <td className="num">{fmtMoney(q.bid_price_cents)}</td>
                      <td>{q.included_in_median ? '是' : '否'}</td>
                      <td className="small">
                        {q.exclusion_reasons?.length ? q.exclusion_reasons.map(reasonLabel).join('、') : '—'}
                      </td>
                      <td className="nowrap">{fmtTime(q.update_time ?? q.fetched_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {v?.reasons?.length ? (
            <div className="muted small" style={{ marginBottom: 12 }}>
              估值说明：{v.reasons.map(reasonLabel).join('、')}
            </div>
          ) : null}

          <div className="panel-title">信号证据</div>
          {detailSignals.length === 0 ? (
            <div className="muted" style={{ marginBottom: 12 }}>
              当前无充分依据的信号。无机会时不编造建议。
            </div>
          ) : (
            <div className="grid" style={{ gap: 10, marginBottom: 12 }}>
              {detailSignals.map((s, i) => (
                <div className="panel" key={s.id ?? `${s.signal_type}-${i}`}>
                  <SignalEvidenceView s={s} />
                </div>
              ))}
            </div>
          )}

          <button className="btn primary" type="button" disabled={joining} onClick={() => void joinWatch(detail.market_hash_name)}>
            加入自选
          </button>
        </Drawer>
      ) : null}
    </div>
  );
}
