import { ItemLabel } from '../components/common/ItemLabel';
import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import type { EChartsOption } from 'echarts';
import { apiPost, errorMessage } from '../api/client';
import type { Dashboard } from '../api/types';
import { Chart, CHART_COLORS, baseTooltip } from '../components/common/Chart';
import { DirectionBadge, SignalEvidenceView, SignalRowLink, SignalTypeLabel } from '../components/common/SignalKit';
import { EmptyState, ErrorBox, Loading, Seg, useApi, useToast } from '../components/common/Ui';
import { freshnessLabel, tradableLabel } from '../components/holdings/labels';
import {
  fmtAge,
  fmtMoney,
  fmtPct,
  fmtShortTime,
  fmtSignedMoney,
  fmtSignedPct,
  fmtTime,
  reasonLabel,
  trendClass,
} from '../lib/format';

type RangeKey = '1d' | '7d' | '30d' | 'all';

const RANGE_OPTIONS: { value: RangeKey; label: string }[] = [
  { value: '1d', label: '1日' },
  { value: '7d', label: '7日' },
  { value: '30d', label: '30日' },
  { value: 'all', label: '全部' },
];

const UNCALC_REASONS = new Set(['no_baseline', 'zero_denominator', 'insufficient_samples', 'flow_without_segment']);

function MetricCard({
  title,
  value,
  valueClass,
  sub,
}: {
  title: string;
  value: string;
  valueClass?: string;
  sub?: string;
}) {
  return (
    <div className="panel">
      <div className="panel-title">{title}</div>
      <div className={`num ${valueClass ?? ''}`} style={{ fontSize: 22, fontWeight: 600 }}>
        {value}
      </div>
      {sub ? <div className="muted small" style={{ marginTop: 6 }}>{sub}</div> : null}
    </div>
  );
}

export default function OverviewPage({configured,rejected}:{configured?:boolean;rejected?:boolean}) {
  const toast = useToast();
  const [range, setRange] = useState<RangeKey>('7d');
  const [refreshing, setRefreshing] = useState(false);
  const [demoBusy, setDemoBusy] = useState(false);
  const { data, loading, error, reload } = useApi<Dashboard>(`/dashboard?range=${range}`);

  const chartOption = useMemo<EChartsOption>(() => {
    const series = data?.performance?.series ?? [];
    const times = series.map((p) => fmtShortTime(p.at));
    return {
      color: [CHART_COLORS.portfolio, CHART_COLORS.benchmark],
      tooltip: {
        ...baseTooltip(),
        valueFormatter: (v) => (typeof v === 'number' ? fmtSignedPct(v) : '—'),
      },
      legend: { data: ['组合收益率', '大盘'], textStyle: { color: CHART_COLORS.text }, top: 0 },
      grid: { left: 48, right: 16, top: 36, bottom: 28 },
      xAxis: {
        type: 'category',
        data: times,
        axisLabel: { color: CHART_COLORS.axis, fontSize: 11 },
        axisLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      yAxis: {
        type: 'value',
        axisLabel: {
          color: CHART_COLORS.axis,
          formatter: (v: number) => `${(v * 100).toFixed(1)}%`,
        },
        splitLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      series: [
        {
          name: '组合收益率',
          type: 'line',
          showSymbol: series.length < 24,
          data: series.map((p) => p.portfolio_return),
          connectNulls: false,
        },
        {
          name: '大盘',
          type: 'line',
          showSymbol: series.length < 24,
          data: series.map((p) => p.benchmark_return),
          connectNulls: false,
        },
      ],
    };
  }, [data]);

  const startDemo = async () => {
    if (!window.confirm('进入演示模式：将切换到独立演示库并加载模拟数据（不代表实时行情），正式库不受影响。继续？')) return;
    setDemoBusy(true);
    try {
      await apiPost('/demo/start');
      window.location.reload();
    } catch (e) {
      toast(`进入演示失败：${errorMessage(e)}`, 'err');
      setDemoBusy(false);
    }
  };

  const refreshQuotes = async () => {
    if (data?.demo) {
      toast('演示模式不发起外部刷新，仅使用模拟数据', 'info');
      void reload();
      return;
    }
    setRefreshing(true);
    try {
      const res = await apiPost<{ queued?: number; note?: string }>('/sync/refresh', { scope: 'all' });
      toast(res.note ? res.note : `已安排 ${res.queued ?? 0} 项更新，稍后自动显示。`, 'ok');
      void reload();
    } catch (e) {
      toast(`刷新失败：${errorMessage(e)}`, 'err');
    } finally {
      setRefreshing(false);
    }
  };

  if (loading && !data) return <Loading text="加载总览中…" />;
  if (error && !data) return <ErrorBox message={error} onRetry={reload} />;
  if (!data) return <EmptyState title="暂无总览数据" />;

  const empty = data.first_run === true || data.holdings.count === 0;
  const todayUncalc =
    data.today.market_change_cents === null ||
    data.today.market_return === null ||
    (data.today.reasons ?? []).some((r) => UNCALC_REASONS.has(r));
  const todayReasonText = (data.today.reasons ?? []).map(reasonLabel).join('；') || '暂无基线/不可算';
  const positions = [...(data.positions ?? [])]
    .sort((a, b) => (b.market_value_cents ?? -1) - (a.market_value_cents ?? -1))
    .slice(0, 8);
  const series = data.performance?.series ?? [];
  const needQuotes = !empty && data.holdings.priced_quantity === 0;

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>总览</h1>
          <div className="sub">
            {data.demo ? '模拟数据 · ' : ''}
            更新 {fmtTime(data.as_of)}
          </div>
        </div>
        <div className="row wrap">
          <Seg value={range} options={RANGE_OPTIONS} onChange={setRange} />
          <button className="btn sm" onClick={() => void reload()}>
            重新加载
          </button>
          {!data.demo&&configured===false?<Link className="btn sm primary" to="/start?step=market">连接行情</Link>:<button className="btn sm primary" disabled={refreshing} onClick={() => void refreshQuotes()}>
            {refreshing ? '刷新中…' : '刷新行情'}
          </button>}
        </div>
      </div>

      {error ? <ErrorBox message={error} onRetry={reload} /> : null}

      {!needQuotes && !empty && !rejected && data.banner ? (
        <div className="notice warn" style={{ marginBottom: 10 }}>
          {data.banner}
        </div>
      ) : null}

      {empty ? (
        <div className="panel">
          <EmptyState
            title="还没有饰品，先选一种开始方式"
            action={
              <div className="row wrap" style={{ justifyContent: 'center' }}>
                <Link className="btn primary" to="/import">
                  导入库存
                </Link>
                <button className="btn" disabled={demoBusy} onClick={() => void startDemo()}>
                  {demoBusy ? '切换中…' : '进入演示模式'}
                </button>
                <Link className="btn ghost" to="/start">
                  新手引导
                </Link>
              </div>
            }
          >
            读取 Steam 公开库存或导入 CSV，确认后即可跟踪持仓行情。
          </EmptyState>
        </div>
      ) : (
        <>
          {needQuotes && (!configured || !rejected) ? (
            <div className="notice info" style={{ marginBottom: 10 }}>
              库存已保存。{configured?'首次获取报价可能需要几分钟，未估值的饰品不会按零元计算。':'连接 SteamDT 后就能看到估值和涨跌。'}
              <Link to="/start?step=market"> {configured?'检查行情连接':'带我设置'} →</Link>
            </div>
          ) : null}

          <div
            className="grid"
            style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', marginBottom: 12 }}
          >
            <MetricCard
              title="综合市值（中位估值）"
              value={fmtMoney(data.holdings.market_value_cents)}
              sub={`覆盖 ${data.valuation.median.priced_quantity}/${data.holdings.quantity} 件${
                data.valuation.median.single_source_quantity > 0
                  ? ` · 单一来源 ${data.valuation.median.single_source_quantity} 件`
                  : ''
              }${data.holdings.unpriced_quantity > 0 ? ` · 未估值 ${data.holdings.unpriced_quantity} 件` : ''}`}
            />
            <MetricCard
              title="快速变现"
              value={fmtMoney(data.quick_sale.total_cents)}
              sub={`${!data.quick_sale.fee_known ? '手续费未知·税前 · ' : ''}${!data.quick_sale.depth_known ? '深度未知 · ' : ''}可确认 ${data.quick_sale.known_quantity} 件 · 受限 ${data.quick_sale.restricted_quantity} 件`}
            />
            <MetricCard
              title="今日行情损益"
              value={todayUncalc ? '暂无基线/不可算' : fmtSignedMoney(data.today.market_change_cents)}
              valueClass={todayUncalc ? 'flat' : trendClass(data.today.market_change_cents)}
              sub={
                todayUncalc
                  ? todayReasonText
                  : `${fmtSignedPct(data.today.market_return)} · 期间入库 ${fmtMoney(data.today.inflow_cents)} / 移出 ${fmtMoney(data.today.outflow_cents)} 不计入行情损益`
              }
            />
            <MetricCard
              title="跟踪涨跌"
              value={data.holdings.tracking_pnl_cents === null ? '—' : fmtSignedMoney(data.holdings.tracking_pnl_cents)}
              valueClass={trendClass(data.holdings.tracking_pnl_cents)}
              sub={`相对首次有效报价 · 成本覆盖 ${fmtPct(data.holdings.cost_coverage)} · Steam 独立参考 ${fmtMoney(data.valuation.median.steam_reference_cents)}（不参与中位）`}
            />
          </div>

          <div className="grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', marginBottom: 12 }}>
            <div className="panel">
              <div className="panel-title">大盘指数</div>
              {data.index.value === null || data.index.value === undefined ? (
                <div className="muted">暂无</div>
              ) : (
                <>
                  <div className="num" style={{ fontSize: 22, fontWeight: 600 }}>
                    {Number(data.index.value).toFixed(2)}
                  </div>
                  <div className={`num ${trendClass(data.index.change_pct)}`} style={{ marginTop: 4 }}>
                    {fmtSignedPct(data.index.change_pct)}
                  </div>
                  <div className="muted small" style={{ marginTop: 6 }}>
                    {fmtShortTime(data.index.as_of)}
                  </div>
                </>
              )}
            </div>
            <div className="panel">
              <div className="panel-title">数据新鲜度</div>
              <div className="row wrap">
                <span className={`dot ${data.freshness.status}`} />
                <span className={`badge ${data.freshness.stale ? 'warn' : ''}`}>{freshnessLabel(data.freshness.status)}</span>
              </div>
              <div className="muted small" style={{ marginTop: 8 }}>
                报价 {fmtAge(data.freshness.quote_latest_at)} · 上次同步 {fmtTime(data.freshness.last_sync_at)}
              </div>
            </div>
          </div>

          <div className="panel" style={{ marginBottom: 12 }}>
            <div className="panel-title">
              <span>组合收益率 vs 大盘</span>
              <span className="panel-sub">{RANGE_OPTIONS.find((o) => o.value === range)?.label}</span>
            </div>
            {series.length === 0 ? (
              <EmptyState title="暂无足够历史点">本地从启用起开始积累，无足够历史点</EmptyState>
            ) : (
              <>
                {data.performance.gaps ? (
                  <div className="muted small" style={{ marginBottom: 6 }}>
                    序列存在缺口，曲线按已有本地点位绘制，不补造历史。
                  </div>
                ) : null}
                <Chart option={chartOption} height={260} ariaLabel="组合收益率与大盘对比" />
              </>
            )}
          </div>

          <div className="panel" style={{ marginBottom: 12 }}>
            <div className="panel-title">
              <span>最值得复核的信号</span>
              <Link to="/signals">全部信号</Link>
            </div>
            {(data.signals ?? []).length === 0 ? (
              <div className="muted">暂无触发信号（需至少 20 根日线历史与大盘对齐数据）</div>
            ) : (
              <div className="grid" style={{ gap: 10 }}>
                {data.signals.slice(0, 5).map((s, i) => (
                  <div key={s.id ?? `${s.subject}-${s.signal_type}-${i}`} className="panel" style={{ padding: 10 }}>
                    <SignalRowLink s={s} href={s.id ? `/signals?id=${encodeURIComponent(s.id)}` : '/signals'} />
                    <div style={{ marginTop: 8 }}>
                      <div className="row wrap" style={{ gap: 6, marginBottom: 4 }}>
                        <DirectionBadge direction={s.direction} />
                        <SignalTypeLabel type={s.signal_type} />
                      </div>
                      <SignalEvidenceView s={s} compact />
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="panel">
            <div className="panel-title">
              <span>持仓（按市值）{data.demo ? ' · 模拟数据' : ''}</span>
              <Link to="/holdings">查看全部</Link>
            </div>
            {positions.length === 0 ? (
              <div className="muted">暂无持仓明细</div>
            ) : (
              <div className="table-wrap">
                <table className="data">
                  <thead>
                    <tr>
                      <th>名称</th>
                      <th className="num">数量</th>
                      <th className="num">中位单价</th>
                      <th className="num">市值</th>
                      <th className="num">快速变现</th>
                      <th className="num">浮动盈亏</th>
                      <th>状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {positions.map((p) => (
                      <tr key={p.item_id}>
                        <td className="ellipsis">
                          <Link to={`/holdings/${encodeURIComponent(p.item_id)}`}><ItemLabel name={p.market_hash_name} /></Link>
                        </td>
                        <td className="num">{p.quantity}</td>
                        <td className="num">{fmtMoney(p.median_sell_price_cents)}</td>
                        <td className="num">{fmtMoney(p.market_value_cents)}</td>
                        <td className="num">{fmtMoney(p.quick_sale_total_cents)}</td>
                        <td className={`num ${p.cost_known ? trendClass(p.pnl_cents) : 'muted'}`}>
                          {p.cost_known ? fmtSignedMoney(p.pnl_cents) : '成本未知'}
                        </td>
                        <td>
                          <div className="row wrap" style={{ gap: 4 }}>
                            {p.stale ? <span className="badge warn">陈旧</span> : <span className="badge">有效</span>}
                            <span className="badge">{tradableLabel(p.tradable)}</span>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
