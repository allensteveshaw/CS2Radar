import { ItemLabel } from '../components/common/ItemLabel';
import { FormEvent, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiDelete, apiPatch, apiPost, errorMessage } from '../api/client';
import type { Valuation } from '../api/types';
import { EmptyState, ErrorBox, Loading, Modal, useApi, useToast } from '../components/common/Ui';
import { DemoNote } from '../components/market/shared';
import { centsToYuan, fmtMoney, fmtSignedPct, fmtTime, trendClass, yuanToCents } from '../lib/format';

interface WatchItem {
  id: string;
  market_hash_name: string;
  target_price_cents: number | null;
  created_at: string;
  note: string | null;
  current_price_cents: number | null;
  valuation: Valuation | null;
  target_hit: boolean;
  stale: boolean;
  distance_to_target: number | null;
}

interface WatchlistView {
  items: WatchItem[];
  total?: number;
  demo?: boolean;
}

interface DiscoverSuggest {
  items?: Array<{ market_hash_name?: string }>;
}

const EXAMPLE_NAME = 'AK-47 | Case Hardened (Field-Tested)';

export default function WatchlistPage() {
  const toast = useToast();
  const { data, loading, error, reload } = useApi<WatchlistView>('/watchlist');
  const suggestApi = useApi<DiscoverSuggest>('/discover?limit=50');
  const [name, setName] = useState('');
  const [target, setTarget] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<WatchItem | null>(null);
  const [editTarget, setEditTarget] = useState('');
  const [editError, setEditError] = useState<string | null>(null);

  const suggestions = useMemo(() => {
    const names = (suggestApi.data?.items ?? [])
      .map((it) => it.market_hash_name)
      .filter((n): n is string => Boolean(n));
    return Array.from(new Set(names));
  }, [suggestApi.data]);

  const submitAdd = async (e: FormEvent) => {
    e.preventDefault();
    const market = name.trim();
    if (!market) {
      setFormError('market_hash_name 必填');
      return;
    }
    let targetCny: string | null = null;
    if (target.trim()) {
      const cents = yuanToCents(target.trim());
      if (cents === null || cents <= 0) {
        setFormError('目标价须为正数，最多两位小数（元）');
        return;
      }
      targetCny = target.trim();
    }
    setBusy(true);
    setFormError(null);
    try {
      await apiPost('/watchlist', { market_hash_name: market, target_price_cny: targetCny });
      setName('');
      setTarget('');
      toast('已加入自选', 'ok');
      await reload();
    } catch (err) {
      const msg = errorMessage(err);
      setFormError(msg);
      toast(msg, 'err');
    } finally {
      setBusy(false);
    }
  };

  const openEdit = (item: WatchItem) => {
    setEditing(item);
    setEditTarget(centsToYuan(item.target_price_cents));
    setEditError(null);
  };

  const saveEdit = async () => {
    if (!editing) return;
    let payload: { target_price_cny: string | null };
    if (!editTarget.trim()) {
      payload = { target_price_cny: null };
    } else {
      const cents = yuanToCents(editTarget.trim());
      if (cents === null || cents <= 0) {
        setEditError('目标价须为正数，最多两位小数（元）');
        return;
      }
      payload = { target_price_cny: editTarget.trim() };
    }
    setBusy(true);
    setEditError(null);
    try {
      await apiPatch(`/watchlist/${encodeURIComponent(editing.id)}`, payload);
      toast('目标价已更新', 'ok');
      setEditing(null);
      await reload();
    } catch (err) {
      const msg = errorMessage(err);
      setEditError(msg);
      toast(msg, 'err');
    } finally {
      setBusy(false);
    }
  };

  const removeItem = async (item: WatchItem) => {
    if (!window.confirm(`确认从自选中删除「${item.market_hash_name}」？`)) return;
    setBusy(true);
    try {
      await apiDelete(`/watchlist/${encodeURIComponent(item.id)}`);
      toast('已删除自选', 'ok');
      await reload();
    } catch (err) {
      toast(errorMessage(err), 'err');
    } finally {
      setBusy(false);
    }
  };

  if (loading && !data) return <Loading text="加载自选中…" />;

  const items = data?.items ?? [];

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>自选</h1>
          <div className="sub">目标价监测与到价提示</div>
        </div>
        <button className="btn sm" type="button" onClick={() => void reload()}>
          刷新
        </button>
      </div>

      <ErrorBox message={error} onRetry={reload} />
      <DemoNote demo={data?.demo} />

      <div className="notice" style={{ marginBottom: 12 }}>
        自选目标价用于监测；到价仅提示，不构成建议。可从
        <Link to="/discover"> 发现 </Link>
        页加入未持有品种。
      </div>

      <form className="panel" onSubmit={(e) => void submitAdd(e)} style={{ marginBottom: 12 }}>
        <div className="panel-title">添加自选</div>
        <div className="row wrap" style={{ alignItems: 'flex-end' }}>
          <div className="field" style={{ flex: '1 1 240px' }}>
            <label htmlFor="wl-name">市场名称（market_hash_name）</label>
            <input
              id="wl-name"
              className={`input ${formError && !name.trim() ? 'invalid' : ''}`}
              list="wl-suggest"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="完整 Steam 市场名，含磨损"
              maxLength={200}
              required
            />
            <datalist id="wl-suggest">
              {suggestions.map((n) => (
                <option key={n} value={n} />
              ))}
            </datalist>
          </div>
          <div className="field" style={{ width: 140 }}>
            <label htmlFor="wl-target">目标价（元，可空）</label>
            <input
              id="wl-target"
              className="input"
              inputMode="decimal"
              value={target}
              onChange={(e) => setTarget(e.target.value)}
              placeholder="如 120.00"
            />
          </div>
          <button className="btn primary" type="submit" disabled={busy}>
            添加
          </button>
          <button
            className="btn ghost sm"
            type="button"
            onClick={() => {
              setName(EXAMPLE_NAME);
              setFormError(null);
            }}
          >
            填入示例名称
          </button>
        </div>
        {formError ? (
          <div className="notice err" style={{ marginTop: 8 }}>
            {formError}
          </div>
        ) : null}
        <div className="muted small" style={{ marginTop: 6 }}>
          示例按钮仅填充输入框文本，不会伪造行情。名称候选来自发现页已覆盖名录（可能为空）。
        </div>
      </form>

      {items.length === 0 && !error ? (
        <EmptyState
          title="暂无自选"
          action={
            <div className="row wrap" style={{ justifyContent: 'center' }}>
              <Link className="btn sm" to="/discover">
                去发现页挑选
              </Link>
              <Link className="btn sm" to="/settings">
                配置数据源
              </Link>
            </div>
          }
        >
          添加希望监测的完整市场名称。无报价时显示「暂无报价」，不会用 0 代替。
        </EmptyState>
      ) : null}

      {items.length > 0 ? (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>名称</th>
                <th className="num">当前中位价</th>
                <th className="num">目标价</th>
                <th className="num">距目标</th>
                <th>到价</th>
                <th>加入时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {items.map((it) => (
                <tr key={it.id}>
                  <td>
                    <div className="ellipsis" title={it.market_hash_name}>
                      <ItemLabel name={it.market_hash_name} />
                    </div>
                    {it.stale ? (
                      <span className="badge warn" style={{ marginTop: 4 }}>
                        陈旧
                      </span>
                    ) : null}
                  </td>
                  <td className="num">
                    {it.current_price_cents === null || it.current_price_cents === undefined
                      ? '暂无报价'
                      : fmtMoney(it.current_price_cents)}
                  </td>
                  <td className="num">{it.target_price_cents == null ? '—' : fmtMoney(it.target_price_cents)}</td>
                  <td className={`num ${trendClass(it.distance_to_target)}`}>{fmtSignedPct(it.distance_to_target)}</td>
                  <td>
                    {it.target_hit ? (
                      <span className="badge warn" title="已到价提示，非交易建议">
                        已到价提示，非交易建议
                      </span>
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                  <td className="nowrap">{fmtTime(it.created_at)}</td>
                  <td>
                    <div className="row wrap">
                      <button className="btn sm" type="button" disabled={busy} onClick={() => openEdit(it)}>
                        编辑目标价
                      </button>
                      <button className="btn sm danger" type="button" disabled={busy} onClick={() => void removeItem(it)}>
                        删除
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}

      {editing ? (
        <Modal title={`编辑目标价 · ${editing.market_hash_name}`} onClose={() => setEditing(null)}>
          <div className="field">
            <label htmlFor="wl-edit-target">目标价（元，留空表示清除）</label>
            <input
              id="wl-edit-target"
              className="input"
              inputMode="decimal"
              value={editTarget}
              onChange={(e) => setEditTarget(e.target.value)}
            />
          </div>
          {editError ? (
            <div className="notice err" style={{ marginTop: 8 }}>
              {editError}
            </div>
          ) : null}
          <div className="row" style={{ marginTop: 12, justifyContent: 'flex-end' }}>
            <button className="btn" type="button" onClick={() => setEditing(null)}>
              取消
            </button>
            <button className="btn primary" type="button" disabled={busy} onClick={() => void saveEdit()}>
              保存
            </button>
          </div>
        </Modal>
      ) : null}
    </div>
  );
}
