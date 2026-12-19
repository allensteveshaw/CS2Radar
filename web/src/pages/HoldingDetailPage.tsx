import { ItemLabel } from '../components/common/ItemLabel';
import { useState } from 'react';
import { DailyBars, type DailyBar } from '../components/market/DailyBars';
import { HoldingAdvice } from '../components/market/ItemLookup';
import { useInterval } from '../components/common/Ui';
import { Link, useParams } from 'react-router-dom';
import { apiPost, errorMessage } from '../api/client';
import type { HoldingItem, InventoryEvent, SignalEvidence } from '../api/types';
import { SignalEvidenceView } from '../components/common/SignalKit';
import { EmptyState, ErrorBox, Loading, useApi, useToast } from '../components/common/Ui';
import { CostEditModal } from '../components/holdings/CostEditModal';
import { coverageLabel, dash, eventTypeLabel, tradableLabel } from '../components/holdings/labels';
import {
  PLATFORM_NAMES,
  fmtMoney,
  fmtShortTime,
  fmtSignedMoney,
  fmtSignedPct,
  fmtTime,
  reasonLabel,
  trendClass,
} from '../lib/format';

interface HoldingDetail extends HoldingItem {
  average_7d?: { price_cents: number; fetched_at: string; currency_assumed: boolean } | null;
  daily_bars?: DailyBar[];
  signals: SignalEvidence[];
  events: InventoryEvent[];
  market_value_cents: number | null;
  pnl_cents: number | null;
  tracking_pnl_cents: number | null;
  tracking_pct: number | null;
  stale: boolean;
  demo?: boolean;
}

function detailsText(details: Record<string, unknown> | null | undefined): string {
  if (!details) return '—';
  try {
    return JSON.stringify(details);
  } catch {
    return '—';
  }
}

export default function HoldingDetailPage() {
  const { itemId } = useParams();
  const toast = useToast();
  const path = itemId ? `/holdings/${encodeURIComponent(itemId)}` : null;
  const { data, loading, error, reload } = useApi<HoldingDetail>(path);
  const [editing, setEditing] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  useInterval(() => { if (!loading && !editing) void reload(); }, data?.demo ? null : 10000);

  const refreshQuotes = async () => {
    if (!data || data.demo) return reload();
    setRefreshing(true);
    try {
      const result = await apiPost<{queued: number}>('/sync/refresh', {
        scope: 'research', market_hash_name: data.market_hash_name,
      });
      toast(result.queued ? '报价、七日均价和日线已排队，页面每 10 秒更新' : '行情任务已在队列中', 'ok');
    } catch (e) {
      toast(errorMessage(e), 'err');
    } finally {
      setRefreshing(false);
    }
  };
  const [watchBusy, setWatchBusy] = useState(false);

  const addWatch = async () => {
    if (!data) return;
    setWatchBusy(true);
    try {
      await apiPost('/watchlist', { market_hash_name: data.market_hash_name, target_price_cny: null });
      toast('已加入自选', 'ok');
    } catch (e) {
      toast(`加入自选失败：${errorMessage(e)}`, 'err');
    } finally {
      setWatchBusy(false);
    }
  };

  if (!itemId) {
    return (
      <EmptyState title="未指定持仓" action={<Link className="btn" to="/holdings">返回仓库</Link>}>
        缺少持仓标识。
      </EmptyState>
    );
  }
  if (loading && !data) return <Loading text="加载持仓详情中…" />;
  if (error && !data) {
    const missing = error.includes('未找到');
    return (
      <div>
        <EmptyState
          title={missing ? '未找到该持仓' : '加载失败'}
          action={
            <div className="row wrap" style={{ justifyContent: 'center' }}>
              <Link className="btn" to="/holdings">
                返回仓库
              </Link>
              {!missing ? (
                <button className="btn" onClick={() => void reload()}>
                  重试
                </button>
              ) : null}
            </div>
          }
        >
          {error}
        </EmptyState>
      </div>
    );
  }
  if (!data) return <EmptyState title="暂无详情" />;

  const v = data.valuation;
  const quotes = v?.platform_quotes ?? [];


  return (
    <div>
      <div className="page-head">
        <div>
          <h1><ItemLabel name={data.market_hash_name} detail /></h1>
          <div className="sub">
            {data.demo ? '模拟数据 · ' : ''}
            数量 {data.quantity} · {tradableLabel(data.tradable)}
            {data.acquired_date ? ` · 成本日期 ${data.acquired_date}` : ' · 成本日期未知'}
          </div>
        </div>
        <div className="row wrap">
          <Link className="btn sm" to="/holdings">
            返回仓库
          </Link>
          <button className="btn sm" onClick={() => setEditing(true)}>
            编辑成本
          </button>
          <button className="btn sm" disabled={watchBusy} onClick={() => void addWatch()}>
            {watchBusy ? '提交中…' : '加入自选'}
          </button>
          <button className="btn sm" disabled={refreshing} onClick={() => void refreshQuotes()}>
            {data.demo ? "刷新" : "刷新行情"}
          </button>
        </div>
      </div>

      {error ? <ErrorBox message={error} onRetry={reload} /> : null}
      {data.stale ? (
        <div className="notice warn" style={{ marginBottom: 10 }}>
          该标的报价陈旧，估值与信号已降级。
        </div>
      ) : null}

      <div className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-title">历史行情 · 人民币</div>
        <DailyBars bars={data.daily_bars ?? []} />
      </div>
      <HoldingAdvice key={data.market_hash_name} name={data.market_hash_name} />
      <div className="panel" style={{marginBottom:12}}>
        <div className="panel-title">标识</div>
        <dl className="kv">
          <dt>item_id</dt>
          <dd className="mono">{data.item_id}</dd>
          <dt>asset_id</dt>
          <dd className="mono">{dash(data.asset_id)}</dd>
          <dt>本地标识</dt>
          <dd>{data.local_only ? '是' : '否'}</dd>
          <dt>需人工匹配</dt>
          <dd>{data.needs_manual_match ? '是' : '否'}</dd>
          <dt>备注</dt>
          <dd>{dash(data.notes)}</dd>
        </dl>
      </div>

      <div className="grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', marginBottom: 12 }}>
        <div className="panel">
          <div className="panel-title">中位估值</div>
          <dl className="kv">
            <dt>七日均价</dt>
            <dd className="num">{data.average_7d ? fmtMoney(data.average_7d.price_cents) : '—'}</dd>
            <dt>均价采集</dt>
            <dd>{data.average_7d ? fmtShortTime(data.average_7d.fetched_at) + (data.average_7d.currency_assumed ? ' · 按人民币计' : '') : (data.demo ? '暂无数据' : '点击刷新行情')}</dd>
            <dt>中位单价</dt>
            <dd className="num">{fmtMoney(v?.median_sell_price_cents)}</dd>
            <dt>市值</dt>
            <dd className="num">{fmtMoney(data.market_value_cents ?? v?.median_market_value_cents)}</dd>
            <dt>覆盖</dt>
            <dd>{coverageLabel(v?.coverage)}</dd>
            <dt>Steam 独立参考</dt>
            <dd className="num">{fmtMoney(v?.steam_sell_price_cents)}（不参与中位）</dd>
            <dt>原因</dt>
            <dd>{v?.reasons?.length ? v.reasons.map(reasonLabel).join('；') : '—'}</dd>
          </dl>
        </div>
        <div className="panel">
          <div className="panel-title">快速变现</div>
          <dl className="kv">
            <dt>单件</dt>
            <dd className="num">{fmtMoney(v?.quick_sale_per_item_cents)}</dd>
            <dt>合计</dt>
            <dd className="num">{fmtMoney(v?.quick_sale_total_cents)}</dd>
            <dt>手续费</dt>
            <dd>{v ? (v.fee_known ? '已知' : '未知·税前') : '—'}</dd>
            <dt>深度</dt>
            <dd>{v ? (v.depth_known ? '已知' : '未知') : '—'}</dd>
            <dt>求购来源</dt>
            <dd>{v?.quick_sale_bid_source ? PLATFORM_NAMES[v.quick_sale_bid_source] ?? v.quick_sale_bid_source : '—'}</dd>
            <dt>受限数量</dt>
            <dd>{v ? v.restricted_quantity : '—'}</dd>
            <dt>无价数量</dt>
            <dd>{v ? v.unknown_price_quantity : '—'}</dd>
          </dl>
        </div>
        <div className="panel">
          <div className="panel-title">成本与跟踪</div>
          <dl className="kv">
            <dt>成本价</dt>
            <dd className="num">{data.acquired_price_cents === null ? '未知' : fmtMoney(data.acquired_price_cents)}</dd>
            <dt>成本日期</dt>
            <dd>{dash(data.acquired_date)}</dd>
            <dt>跟踪基准</dt>
            <dd className="num">{fmtMoney(data.tracking_base_price_cents)}</dd>
            <dt>基准时间</dt>
            <dd>{fmtTime(data.tracking_base_at)}</dd>
            <dt>跟踪涨跌</dt>
            <dd className={`num ${trendClass(data.tracking_pnl_cents)}`}>
              {data.tracking_pnl_cents === null ? '—' : fmtSignedMoney(data.tracking_pnl_cents)}
              {data.tracking_pct !== null && data.tracking_pct !== undefined ? ` · ${fmtSignedPct(data.tracking_pct)}` : ''}
            </dd>
            <dt>浮动盈亏</dt>
            <dd className={`num ${data.acquired_price_cents === null ? 'muted' : trendClass(data.pnl_cents)}`}>
              {data.acquired_price_cents === null ? '成本未知' : fmtSignedMoney(data.pnl_cents)}
            </dd>
          </dl>
          <div className="muted small" style={{ marginTop: 8 }}>
            编辑成本不会覆盖跟踪基准价。
          </div>
        </div>
      </div>

      <div className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-title">原始报价</div>
        {quotes.length === 0 ? (
          <div className="muted">暂无平台报价</div>
        ) : (
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr>
                  <th>平台</th>
                  <th className="num">在售价</th>
                  <th className="num">在售数</th>
                  <th className="num">求购价</th>
                  <th className="num">求购数</th>
                  <th>币种</th>
                  <th>采集时间</th>
                  <th>纳入中位</th>
                  <th>排除原因</th>
                </tr>
              </thead>
              <tbody>
                {quotes.map((q, i) => {
                  const name = PLATFORM_NAMES[q.platform] ?? q.raw_platform ?? q.platform;
                  const raw =
                    q.raw_platform && q.raw_platform.toLowerCase() !== q.platform.toLowerCase()
                      ? `（${q.raw_platform}）`
                      : '';
                  return (
                    <tr key={`${q.platform}-${q.raw_platform}-${i}`}>
                      <td>
                        {name}
                        {raw}
                      </td>
                      <td className="num">{fmtMoney(q.sell_price_cents)}</td>
                      <td className="num">{q.sell_count === null ? '—' : q.sell_count}</td>
                      <td className="num">{q.excluded_bid_cents ? <span title="求购价高于同平台在售价，已排除于变现和价差信号" style={{color:'#edb75c'}}>异常 · {fmtMoney(q.excluded_bid_cents)}</span> : fmtMoney(q.bid_price_cents)}</td>
                      <td className="num">{q.bid_count === null ? '—' : q.bid_count}</td>
                      <td>{q.currency || '—'}</td>
                      <td>{fmtShortTime(q.fetched_at)}</td>
                      <td>{q.included_in_median ? '是' : '否'}</td>
                      <td>{q.exclusion_reasons?.length ? q.exclusion_reasons.map(reasonLabel).join('；') : '—'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-title">该标的信号</div>
        {(data.signals ?? []).length === 0 ? (
          <div className="muted">暂无触发信号</div>
        ) : (
          <div className="grid" style={{ gap: 12 }}>
            {data.signals.map((s, i) => (
              <div key={s.id ?? `${s.signal_type}-${i}`} className="panel" style={{ padding: 10 }}>
                <div className="row" style={{ marginBottom: 6 }}>
                  <Link to={s.id ? `/signals?id=${encodeURIComponent(s.id)}` : '/signals'}>
                    查看信号详情
                  </Link>
                </div>
                <SignalEvidenceView s={s} />
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="panel">
        <div className="panel-title">事件历史</div>
        <div className="muted small" style={{ marginBottom: 8 }}>
          事件为导入/手工操作记录，不推断成交。
        </div>
        {(data.events ?? []).length === 0 ? (
          <div className="muted">暂无事件</div>
        ) : (
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>类型</th>
                  <th className="num">数量</th>
                  <th className="num">价格</th>
                  <th>详情</th>
                </tr>
              </thead>
              <tbody>
                {data.events.map((ev, i) => (
                  <tr key={ev.id ?? `${ev.at}-${i}`}>
                    <td className="nowrap">{fmtTime(ev.at)}</td>
                    <td>{eventTypeLabel(ev.event_type)}</td>
                    <td className="num">{ev.quantity === null || ev.quantity === undefined ? '—' : ev.quantity}</td>
                    <td className="num">{fmtMoney(ev.price_cents)}</td>
                    <td className="small mono" style={{ maxWidth: 280, wordBreak: 'break-all' }}>
                      {detailsText(ev.details)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {editing ? (
        <CostEditModal item={data} onClose={() => setEditing(false)} onSaved={() => void reload()} />
      ) : null}
    </div>
  );
}
