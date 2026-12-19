import { ItemLabel } from '../common/ItemLabel';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiGet, apiPost, errorMessage } from '../../api/client';

interface Status {
  coverage?: { visible: number; reported: number; missing: number };
  steam_id: string | null;
  last_import: string | null;
  demo: boolean;
  retry_after: number;
}
interface Item { item_id: string; market_hash_name: string; quantity: number }
interface Preview {
  matches?: {name:string;asset:string}[];
  coverage: NonNullable<Status['coverage']>;
  steam_id: string;
  count: number;
  token: string;
  summary: { added: number; removed: number; changed: number; unchanged: number };
  added: Item[];
  removed: Item[];
  changed: { item_id: string; changes: Record<string, unknown[]> }[];
}

async function inventoryFile(file: File) {
  if (file.size > 32 * 1024 * 1024) throw new Error('库存文件超过 32 MB');
  const page = JSON.parse(await file.text());
  if (!Array.isArray(page?.assets) || !Array.isArray(page?.descriptions)) {
    throw new Error('请选择包含 assets 和 descriptions 的 Steam 库存 JSON 文件。');
  }
  // Drop images, markup, inspect links and other unused Steam metadata before upload.
  const pick = (row: Record<string, unknown>, keys: string[]) =>
    Object.fromEntries(keys.map(k => [k, row[k]]));
  return {
    success: page.success, total_inventory_count: page.total_inventory_count, more_items: page.more_items,
    assets: page.assets.map((row: Record<string, unknown>) =>
      pick(row, ['appid','contextid','assetid','classid','instanceid','amount'])),
    descriptions: page.descriptions.map((row: Record<string, unknown>) =>
      pick(row, ['appid','classid','instanceid','market_hash_name','tradable'])),
  };
}

export default function SteamImport({onImported}:{onImported?:()=>void} = {}) {
  const [status, setStatus] = useState<Status>();
  const [profile, setProfile] = useState('');
  const [preview, setPreview] = useState<Preview>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [done, setDone] = useState('');
  const [wait, setWait] = useState(0);
  const [until, setUntil] = useState(0);

  async function refresh() {
    const data = await apiGet<Status>('/inventory/steam');
    setStatus(data);
    const id = data.steam_id;
    if (id) setProfile(old => data.last_import ? id : old || id);
    setUntil(Date.now() + data.retry_after * 1000);
    setWait(data.retry_after);
  }
  useEffect(() => { void refresh().catch(e => setError(errorMessage(e))); }, []);
  useEffect(() => {
    if (until <= Date.now()) return;
    const update = () => setWait(Math.max(0, Math.ceil((until - Date.now()) / 1000)));
    const timer = window.setInterval(update, 1000);
    document.addEventListener('visibilitychange', update);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', update);
    };
  }, [until]);

  async function read(file?: File) {
    setBusy(true);
    setError('');
    setPreview(undefined);
    setDone('');
    try {
      setPreview(await apiPost<Preview>('/inventory/steam/preview', {
        profile: profile.trim(), snapshot: file ? await inventoryFile(file) : undefined, allow_partial: true,
      }));
    } catch (e) {
      setError(e instanceof SyntaxError ? '文件格式有误，请选择完整的库存 JSON。' : errorMessage(e));
    } finally {
      await refresh().catch(() => undefined);
      setBusy(false);
    }
  }

  async function confirm() {
    if (!preview) return;
    setBusy(true);
    setError('');
    try {
      await apiPost('/inventory/steam/confirm', { token: preview.token });
      setDone('已导入 ' + preview.count + ' 条库存记录。');
      onImported?.();
      setPreview(undefined);
      await refresh();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  const id = profile.trim().replace(/^https:\/\/steamcommunity\.com\/profiles\//,'').replace(/\/$/,'');
  const valid = /^7656119\d{10}$/.test(id);
  return <section className="panel" style={{ marginBottom: 18 }}>
    <div className="panel-title">Steam 公开库存</div>
    {status?.demo ? <div className="notice">退出演示模式后即可读取个人仓库。</div> : <>
      <p className="muted">登录 Steam 后，<a href="https://steamcommunity.com/my/" target="_blank" rel="noreferrer">打开我的个人主页 ↗</a>，等页面跳转后，复制浏览器地址栏里的完整链接。也可直接填 17 位 SteamID。</p>
      <p className="small muted">例如 steamcommunity.com/id/你的昵称/ 或 steamcommunity.com/profiles/17位数字/。只读取公开的 CS2 库存，不需要密码、Cookie 或 Steam API 密钥。</p>
      <div className="row wrap">
        <input className="input" style={{flex:'1 1 270px', minWidth:0}} aria-label="Steam 主页或 SteamID64"
          value={profile} placeholder="Steam 个人主页链接或 SteamID64" disabled={busy || !!status?.last_import}
          onChange={e => {setProfile(e.target.value.trim().replace(/^(?:https?:\/\/)?steamcommunity\.com\//i,'https://steamcommunity.com/').replace(/^(https:\/\/steamcommunity\.com\/(?:id|profiles)\/[^/?#]+)(?:\/inventory)?\/?(?:[?#].*)?$/i,'$1/')); setPreview(undefined); setError('');}} />
        <button className="btn primary" disabled={busy || !profile.trim() || wait > 0}
          onClick={() => void read()}>{busy ? '处理中…' : wait > 0 ? '等待 ' + wait + ' 秒' : '读取并预览'}</button>
      </div>
      <details style={{marginTop:12}}><summary style={{cursor:'pointer'}}>读不到库存，或不想公开？</summary>
        <p>可在 Steam「编辑个人资料 → 隐私设置」检查库存可见性。公开后其他人也能看到你的库存，请自行决定。</p>
        <p>保留私密设置也可以用下方文件导入、<Link to="/import">导入表格</Link> 或到 <Link to="/holdings">仓库手动添加</Link>。读取失败时，原有库存保持不变。</p>
      </details>
      {status?.last_import && <p className="muted small">上次同步 {new Date(status.last_import).toLocaleString('zh-CN')}</p>}
      {!!status?.coverage?.missing && <p className="notice warn">上次仅收到 {status.coverage.visible} / {status.coverage.reported} 件，缺少 {status.coverage.missing} 件明细。稍后重新同步可以补齐新出现的资产。</p>}
      {wait > 60 && <p className="notice warn">Steam 限流中。冷却结束后可手动读取，或使用下方文件导入。</p>}
      <details style={{marginTop:14}} open={wait > 60 || undefined}>
        <summary style={{cursor:'pointer'}}>从 Steam 库存 JSON 文件导入</summary>
        <p className="muted small">{valid ? <a href={'https://steamcommunity.com/inventory/' + id + '/730/2?l=english&count=2000'} target="_blank" rel="noreferrer">打开本账号的 Steam 库存数据 ↗</a> : '请先填写 17 位 SteamID64。'}　将完整响应另存为 JSON，再选择文件并核对账号。若还有下一页，请使用上方在线读取。</p>
        <input style={{maxWidth:'100%'}} aria-label="库存 JSON" type="file" accept=".json,application/json" disabled={busy || !valid}
          onChange={e => {const file=e.target.files?.[0]; e.target.value=''; if (file) void read(file);}} />
      </details>
    </>}
    {error && <p role="alert" className="notice err">{error}</p>}
    {done && <p className="notice ok">{done} <Link to="/holdings">查看仓库 →</Link></p>}
    {preview && <div style={{marginTop:16}}>
      <strong>Steam {preview.steam_id} · {preview.count} 条资产</strong>
      {!!preview.matches?.length && <div className="notice info">
        将按市场名关联 {preview.matches.length} 件 BUFF 补录，保留原成本。请核对后确认。
        <details><summary>查看关联明细</summary>{preview.matches.map(m=><div key={m.asset}><ItemLabel name={m.name} compact /> → {m.asset}</div>)}</details>
      </div>}
      {!!preview.coverage?.missing && <p className="notice warn">Steam 报告 {preview.coverage.reported} 件，缺少 {preview.coverage.missing} 件明细。本次只更新已返回的资产，绝不移出其他持仓。</p>}
      <p>新增 {preview.summary.added}　移出 {preview.summary.removed}　更新 {preview.summary.changed}　相同 {preview.summary.unchanged}</p>
      <div style={{maxHeight:230,overflow:'auto',overflowWrap:'anywhere'}}>
        {preview.removed.map(x => <div key={x.item_id} style={{color:'#f69e80'}}>移出　<ItemLabel name={x.market_hash_name} compact /> × {x.quantity} · {x.item_id}</div>)}
        {preview.changed.map(x => <div key={x.item_id}>更新　{x.item_id} · {Object.entries(x.changes).map(([k,v]) => (k === 'quantity' ? '数量' : '交易状态') + ' ' + v.join(' → ')).join('，')}</div>)}
        {preview.added.map(x => <div key={x.item_id}>新增　<ItemLabel name={x.market_hash_name} compact /> × {x.quantity} · {x.item_id}</div>)}
      </div>
      <div className="row wrap" style={{marginTop:12}}>
        <button className="btn primary" onClick={() => void confirm()} disabled={busy}>{preview.coverage?.missing ? '仅导入可见的 ' + preview.count + ' 件' : preview.removed.length ? '确认导入并移出 ' + preview.removed.length + ' 条' : '确认导入'}</button>
        <button className="btn" disabled={busy} onClick={() => setPreview(undefined)}>取消</button>
      </div>
    </div>}
  </section>;
}
