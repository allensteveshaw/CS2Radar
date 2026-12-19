import { useMemo, useState } from 'react';
import { ItemLabel, useItems } from '../components/common/ItemLabel';
import { Link } from 'react-router-dom';
import { apiDelete, apiPost, errorMessage } from '../api/client';
import type { HoldingItem } from '../api/types';
import { EmptyState, ErrorBox, Loading, useApi, useDebounced, useToast } from '../components/common/Ui';
import { CostEditModal } from '../components/holdings/CostEditModal';
import { ManualAddModal } from '../components/holdings/ManualAddModal';
import { tradableLabel } from '../components/holdings/labels';
import { fmtMoney, fmtSignedMoney, trendClass } from '../lib/format';

interface HoldingsResponse {
  items: HoldingItem[];
  total: number;
  demo?: boolean;
}

type TradableFilter = 'all' | 'true' | 'false' | 'unknown';
type CostFilter = 'all' | 'true' | 'false';
type SortKey = 'mv_desc' | 'mv_asc' | 'pnl_desc' | 'pnl_asc' | 'name' | 'qty_desc';

function buffPrice(item: HoldingItem) {
  const quote = item.valuation?.platform_quotes?.find(q => q.platform === 'buff' && q.currency === 'CNY' && q.included_in_median);
  return quote?.sell_price_cents ? quote.sell_price_cents * item.quantity : null;
}

function cmpNullable(a: number | null | undefined, b: number | null | undefined, desc: boolean): number {
  const aMiss = a === null || a === undefined;
  const bMiss = b === null || b === undefined;
  if (aMiss && bMiss) return 0;
  if (aMiss) return 1;
  if (bMiss) return -1;
  return desc ? b - a : a - b;
}

export default function HoldingsPage() {
  const toast = useToast();
  const catalog = useItems();
  const { data, loading, error, reload } = useApi<HoldingsResponse>('/holdings');
  const [search, setSearch] = useState('');
  const [gallery, setGallery] = useState(() => localStorage.getItem('holdingsView') !== 'list');
  const [buffOnly, setBuffOnly] = useState(false);
  const q = useDebounced(search, 250).trim().toLowerCase();
  const [tradable, setTradable] = useState<TradableFilter>('all');
  const [hasCost, setHasCost] = useState<CostFilter>('all');
  const [sort, setSort] = useState<SortKey>('mv_desc');
  const [editItem, setEditItem] = useState<HoldingItem | null>(null);
  const [adding, setAdding] = useState(false);
  const [demoBusy, setDemoBusy] = useState(false);

  const items = useMemo(() => {
    let list = [...(data?.items ?? [])];
    if (buffOnly) list = list.filter(i => i.local_only && i.notes?.startsWith('[BUFF待匹配]'));
    if (q) {
      list = list.filter((i) => {
        const name = i.market_hash_name.toLowerCase();
        const asset = (i.asset_id ?? '').toLowerCase();
        const notes = (i.notes ?? '').toLowerCase();
        const id = i.item_id.toLowerCase();
        const zh = catalog[i.market_hash_name]?.zh?.toLowerCase() || '';
        return name.includes(q) || zh.includes(q) || asset.includes(q) || notes.includes(q) || id.includes(q);
      });
    }
    if (tradable === 'unknown') list = list.filter((i) => i.tradable === null);
    else if (tradable === 'true') list = list.filter((i) => i.tradable === true);
    else if (tradable === 'false') list = list.filter((i) => i.tradable === false);
    if (hasCost === 'true') list = list.filter((i) => i.acquired_price_cents !== null);
    else if (hasCost === 'false') list = list.filter((i) => i.acquired_price_cents === null);
    list.sort((a, b) => {
      if (sort === 'name') return (catalog[a.market_hash_name]?.zh || a.market_hash_name).localeCompare(catalog[b.market_hash_name]?.zh || b.market_hash_name, 'zh-CN');
      if (sort === 'qty_desc') return b.quantity - a.quantity;
      if (sort === 'mv_desc') return cmpNullable(a.market_value_cents, b.market_value_cents, true);
      if (sort === 'mv_asc') return cmpNullable(a.market_value_cents, b.market_value_cents, false);
      if (sort === 'pnl_desc') return cmpNullable(a.pnl_cents, b.pnl_cents, true);
      return cmpNullable(a.pnl_cents, b.pnl_cents, false);
    });
    return list;
  }, [data, q, tradable, hasCost, sort, catalog, buffOnly]);

  const totals = useMemo(() => {
    let buff = 0, count = 0, market = 0, priced = 0;
    for (const item of items) {
      const value = buffPrice(item);
      if (value !== null) { buff += value; count += item.quantity; }
      if (item.market_value_cents != null) { market += item.market_value_cents; priced += item.quantity; }
    }
    return {buff, count, market, priced};
  }, [items]);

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

  const removeItem = async (item: HoldingItem) => {
    if (!window.confirm(`确认从仓库移除「${item.market_hash_name}」？此操作记录为移出事件，不推断成交。`)) return;
    try {
      await apiDelete(`/inventory/items/${encodeURIComponent(item.item_id)}`);
      toast('已移除该持仓', 'ok');
      void reload();
    } catch (e) {
      toast(`删除失败：${errorMessage(e)}`, 'err');
    }
  };

  if (loading && !data) return <Loading text="加载仓库中…" />;
  if (error && !data) return <ErrorBox message={error} onRetry={reload} />;

  const empty = (data?.items.length ?? 0) === 0;

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>仓库</h1>
          <div className="sub">
            {data?.demo ? '模拟数据 · ' : ''}
            共 {data?.items.reduce((n,i)=>n+i.quantity,0) ?? 0} 件持仓
          </div>
        </div>
        <div className="row wrap">
          <a className="btn sm" href="/api/inventory/template" download="cs2radar-inventory-template.csv">
            下载 CSV 模板
          </a>
          <Link className="btn sm" to="/import">
            同步库存
          </Link>
          <button className="btn sm" onClick={() => setAdding(true)}>
            手工添加
          </button>
          <button className="btn sm" onClick={() => void reload()}>
            刷新
          </button>
        </div>
      </div>

      {error ? <ErrorBox message={error} onRetry={reload} /> : null}

      {empty ? (
        <div className="panel">
          <EmptyState
            title="仓库为空"
            action={
              <div className="row wrap" style={{ justifyContent: 'center' }}>
                <Link className="btn primary" to="/import">
                  导入库存
                </Link>
                <a className="btn" href="/api/inventory/template" download="cs2radar-inventory-template.csv">
                  下载模板
                </a>
                <button className="btn" onClick={() => setAdding(true)}>
                  手工添加
                </button>
                <button className="btn" disabled={demoBusy} onClick={() => void startDemo()}>
                  {demoBusy ? '切换中…' : '进入演示模式'}
                </button>
              </div>
            }
          >
            从 Steam 读取库存、导入 CSV 或手工录入单件。买入成本可以稍后补录。
          </EmptyState>
        </div>
      ) : (
        <>
          <div className="panel" style={{ marginBottom: 12 }}>
            <div className="row wrap">
              <input
                className="input"
                style={{ flex: '1 1 180px' }}
                placeholder="搜中文名、英文名、资产 ID 或备注"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                aria-label="搜索持仓"
              />
              <select className="select" value={tradable} onChange={(e) => setTradable(e.target.value as TradableFilter)} aria-label="可交易筛选">
                <option value="all">全部可交易状态</option>
                <option value="true">可交易</option>
                <option value="false">不可交易</option>
                <option value="unknown">未知</option>
              </select>
              <select className="select" value={hasCost} onChange={(e) => setHasCost(e.target.value as CostFilter)} aria-label="成本筛选">
                <option value="all">全部成本</option>
                <option value="true">有成本</option>
                <option value="false">成本未知</option>
              </select>
              <select className="select" value={sort} onChange={(e) => setSort(e.target.value as SortKey)} aria-label="排序">
                <option value="mv_desc">市值降序</option>
                <option value="mv_asc">市值升序</option>
                <option value="pnl_desc">盈亏降序</option>
                <option value="pnl_asc">盈亏升序</option>
                <option value="name">名称</option>
                <option value="qty_desc">数量降序</option>
              </select>
            </div>
            <div className="row wrap" style={{ marginTop: 12 }}>
              <span className="muted small" style={{marginRight:'auto'}}>当前显示 {items.length} / {data?.items.length ?? 0} 条</span>
              {data?.items.some(i => i.local_only && i.notes?.startsWith('[BUFF待匹配]')) &&
                <button className={'btn sm'+(buffOnly?' primary':'')} aria-pressed={buffOnly} onClick={()=>setBuffOnly(!buffOnly)}>仅看 BUFF 补录</button>}
              <button className="btn sm" onClick={()=>{
                localStorage.setItem('holdingsView',gallery?'list':'cards');
                setGallery(!gallery);
              }}>{gallery?'切换列表':'切换图鉴'}</button>
            </div>
          </div>

          {items.length > 0 && <div className="row wrap small" style={{margin:'12px 0 16px',gap:16}}>
            <span>筛选内综合估值 <b>{fmtMoney(totals.priced ? totals.market : null)}</b> · {totals.priced} 件</span>
            <span>BUFF 在售价合计 <b>{fmtMoney(totals.count ? totals.buff : null)}</b> · {totals.count} 件</span>
            <span className="muted">{data?.demo?'模拟行情':'SteamDT 报价'} · 仅计有效报价，未单独计算特殊溢价</span>
          </div>}
          {items.length === 0 ? (
            <EmptyState title="没有符合筛选的持仓">请调整搜索或筛选条件。</EmptyState>
          ) : gallery ? (
            <div className="inventory-grid">
              {items.map(i => <Link className="inventory-card" to={`/holdings/${encodeURIComponent(i.item_id)}`} key={i.item_id}>
                <ItemLabel name={i.market_hash_name} />
                <div className="inventory-price">
                  <strong>{fmtMoney(i.market_value_cents)}</strong>
                  <small>{i.notes?.startsWith('[BUFF待匹配]') ? 'BUFF 补录' : tradableLabel(i.tradable)}</small>
                </div>
                <div className="small muted" style={{padding:'0 12px 12px'}}>
                  BUFF {fmtMoney(buffPrice(i))} {i.valuation?.coverage==='single' && ' · 单一来源'}
                </div>
                {i.quantity>1 && <span className="badge">× {i.quantity}</span>}
              </Link>)}
            </div>
          ) : (
            <div className="table-wrap">
              <table className="data">
                <thead>
                  <tr>
                    <th>名称</th>
                    <th className="num">数量</th>
                    <th>可交易</th>
                    <th className="num">成本</th>
                    <th className="num">市值</th>
                    <th className="num">跟踪涨跌</th>
                    <th className="num">浮动盈亏</th>
                    <th>新鲜度</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((item) => (
                    <tr key={item.item_id}>
                      <td>
                        <Link to={`/holdings/${encodeURIComponent(item.item_id)}`}><ItemLabel name={item.market_hash_name}
                          sub={item.asset_id ?? (item.notes?.startsWith('[BUFF待匹配]') ? 'BUFF 补录 · 待匹配' : '本地记录')} /></Link>
                      </td>
                      <td className="num">{item.quantity}</td>
                      <td>{tradableLabel(item.tradable)}</td>
                      <td className="num">{item.acquired_price_cents === null ? '未知' : fmtMoney(item.acquired_price_cents)}</td>
                      <td className="num">{fmtMoney(item.market_value_cents)}</td>
                      <td className={`num ${trendClass(item.tracking_pnl_cents)}`}>
                        {item.tracking_pnl_cents === null || item.tracking_pnl_cents === undefined
                          ? '—'
                          : fmtSignedMoney(item.tracking_pnl_cents)}
                      </td>
                      <td className={`num ${item.acquired_price_cents === null ? 'muted' : trendClass(item.pnl_cents)}`}>
                        {item.acquired_price_cents === null ? '成本未知' : fmtSignedMoney(item.pnl_cents)}
                      </td>
                      <td>{item.stale ? <span className="badge warn">陈旧</span> : <span className="badge">有效</span>}</td>
                      <td>
                        <div className="row wrap" style={{ gap: 4 }}>
                          <button className="btn sm" onClick={() => setEditItem(item)}>
                            编辑成本
                          </button>
                          <button className="btn sm danger" onClick={() => void removeItem(item)}>
                            删除
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {editItem ? (
        <CostEditModal item={editItem} onClose={() => setEditItem(null)} onSaved={() => void reload()} />
      ) : null}
      {adding ? <ManualAddModal onClose={() => setAdding(false)} onSaved={() => void reload()} /> : null}
    </div>
  );
}
