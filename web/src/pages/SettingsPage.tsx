import { useEffect, useState } from 'react';
import { apiGet, apiPatch, apiPost, errorMessage } from '../api/client';
import { useApi, useToast, Loading, ErrorBox, EmptyState } from '../components/common/Ui';
import { fmtTime, fmtShortTime } from '../lib/format';

interface SettingsView {
  demo?: boolean;
  ai: {
    token_plan?: boolean;
    enabled: boolean;
    paused: boolean;
    configured: boolean;
    model: string;
    daily_limit: number;
    digest_reserve: number;
    used_today: number;
    digest_used_today: number;
  };
  notifications: { browser: boolean; cooldown_minutes: number };
  refresh: { holdings_s: number; watchlist_s: number; discover_s: number; market_s: number };
  fees: { buff?: number | null; youshu?: number | null; c5?: number | null; haloskins?: number | null };
  signal_params: Record<string, any>;
  default_signal_params: Record<string, any>;
  rule_version: string;
  steamdt: { configured: boolean; auth_disabled: boolean; demo: boolean };
  usage?: Array<Record<string, any>>;
  scheduler?: Record<string, any>;
}

interface BackupItem {
  name: string;
  path: string;
  bytes: number;
  modified_at: string;
}

const FEE_KEYS: Array<{ key: 'buff' | 'youshu' | 'c5' | 'haloskins'; label: string }> = [
  { key: 'buff', label: 'BUFF' },
  { key: 'youshu', label: '悠悠有品' },
  { key: 'c5', label: 'C5' },
  { key: 'haloskins', label: 'HALOSKINS' },
];

const REFRESH_KEYS: Array<{ key: 'holdings_s' | 'watchlist_s' | 'discover_s' | 'market_s'; label: string; min: number; max: number }> = [
  { key: 'holdings_s', label: '持仓/自选行情刷新间隔（秒）', min: 60, max: 3600 },
  { key: 'watchlist_s', label: '自选刷新间隔（秒）', min: 300, max: 3600 },
  { key: 'market_s', label: '大盘刷新间隔（秒）', min: 60, max: 3600 },
  { key: 'discover_s', label: '发现轮扫间隔（秒）', min: 900, max: 21600 },
];

const PARAM_LABELS: Array<{ group: string; key: string; label: string; step: number }> = [
  { group: 'low_percentile', key: 'window', label: '低分位窗口（bar）', step: 1 },
  { group: 'low_percentile', key: 'threshold', label: '低分位阈值（0-1）', step: 0.01 },
  { group: 'low_percentile', key: 'stabilize_bars', label: '企稳确认 bar 数', step: 1 },
  { group: 'breakout', key: 'window', label: '突破窗口（bar）', step: 1 },
  { group: 'breakout', key: 'min_break_pct', label: '最小突破幅度（0-1）', step: 0.005 },
  { group: 'breakout', key: 'persist_bars', label: '突破持续 bar 数', step: 1 },
  { group: 'relative_strength', key: 'window', label: '相对强弱窗口（bar）', step: 1 },
  { group: 'relative_strength', key: 'strong_threshold', label: '相对强弱阈值（0-1）', step: 0.01 },
  { group: 'spread', key: 'min_net_spread', label: '跨平台最小净价差（0-1）', step: 0.005 },
  { group: 'common', key: 'stale_after_hours', label: '陈旧阈值（小时）', step: 1 },
];

function getParam(params: Record<string, any>, group: string, key: string): number {
  const v = params?.[group]?.[key];
  return typeof v === 'number' ? v : 0;
}

export default function SettingsPage() {
  const toast = useToast();
  const { data, loading, error, reload, setData } = useApi<SettingsView>('/settings');
  const backupsApi = useApi<{ items: BackupItem[] }>('/backup/list');
  const [busy, setBusy] = useState<string | null>(null);
  const [cooldown, setCooldown] = useState('60');
  const [fees, setFees] = useState<Record<string, string>>({});
  const [refresh, setRefresh] = useState<Record<string, string>>({});
  const [params, setParams] = useState<Record<string, any>>({});
  const [analyze, setAnalyze] = useState<{ content: string; mode?: string; status?: string; note?: string } | null>(null);
  const [browserPerm, setBrowserPerm] = useState<string>(
    typeof Notification !== 'undefined' ? Notification.permission : 'unsupported',
  );

  useEffect(() => {
    if (!data) return;
    setCooldown(String(data.notifications?.cooldown_minutes ?? 60));
    const f: Record<string, string> = {};
    for (const { key } of FEE_KEYS) {
      const v = data.fees?.[key];
      f[key] = v === null || v === undefined ? '' : String(v);
    }
    setFees(f);
    const r: Record<string, string> = {};
    for (const { key } of REFRESH_KEYS) r[key] = String(data.refresh?.[key] ?? '');
    setRefresh(r);
    setParams(data.signal_params ?? {});
  }, [data]);

  const patch = async (body: Record<string, unknown>, label: string) => {
    setBusy(label);
    try {
      const res = await apiPatch<SettingsView>('/settings', body);
      setData(res);
      toast('已保存', 'ok');
    } catch (e) {
      toast(`保存失败：${errorMessage(e)}`, 'err');
    } finally {
      setBusy(null);
    }
  };

  const toggleAi = async (enabled: boolean) => {
    if (enabled && !window.confirm('启用付费 AI 摘要：调用 DeepSeek（模型由本机固定配置），每日最多 20 次调用（含 1 次日报预留）。任何失败自动降级为规则日报。继续启用？')) return;
    await patch({ ai: { enabled } }, 'ai');
  };

  const togglePause = async (paused: boolean) => {
    await patch({ ai: { paused } }, 'ai');
  };

  const runDigest = async () => {
    setBusy('digest');
    try {
      await apiPost('/ai/digest', {});
      toast('日报已生成/复核，请到“通知与日报”查看', 'ok');
    } catch (e) {
      toast(`生成失败：${errorMessage(e)}`, 'err');
    } finally {
      setBusy(null);
    }
  };

  const runAnalyze = async () => {
    setBusy('analyze');
    try {
      const res = await apiPost<{ content: string; mode?: string; status?: string; note?: string }>('/ai/analyze', {});
      setAnalyze(res);
      toast(res.mode === 'ai' ? 'AI 摘要已生成' : 'AI 不可用或已关闭，已降级为规则摘要', res.mode === 'ai' ? 'ok' : 'info');
      void reload();
    } catch (e) {
      toast(`分析失败：${errorMessage(e)}`, 'err');
    } finally {
      setBusy(null);
    }
  };

  const saveFees = async () => {
    const body: Record<string, number | null> = {};
    for (const { key } of FEE_KEYS) {
      const raw = (fees[key] ?? '').trim();
      if (raw === '') body[key] = null;
      else {
        const n = Number(raw);
        if (!Number.isFinite(n) || n < 0 || n >= 1) {
          toast(`${key} 手续费率须在 0 到 1 之间的小数（如 0.025 表示 2.5%），留空表示未知`, 'err');
          return;
        }
        body[key] = n;
      }
    }
    await patch({ fees: body }, 'fees');
  };

  const saveRefresh = async () => {
    const body: Record<string, number> = {};
    for (const { key, min, max, label } of REFRESH_KEYS) {
      const n = Number(refresh[key]);
      if (!Number.isFinite(n) || n < min || n > max) {
        toast(`${label} 需在 ${min}~${max} 之间`, 'err');
        return;
      }
      body[key] = Math.round(n);
    }
    await patch({ refresh: body }, 'refresh');
  };

  const saveParams = async () => {
    await patch({ signal_params: params }, 'params');
  };

  const resetParams = async () => {
    if (!data) return;
    if (!window.confirm('恢复信号默认参数？当前自定义参数将被覆盖。')) return;
    await patch({ signal_params: data.default_signal_params }, 'params');
  };

  const saveCooldown = async () => {
    const n = Number(cooldown);
    if (!Number.isFinite(n) || n < 1 || n > 1440) {
      toast('冷却分钟数需在 1~1440 之间', 'err');
      return;
    }
    await patch({ notifications: { cooldown_minutes: Math.round(n) } }, 'cool');
  };

  const requestBrowserPerm = async () => {
    if (typeof Notification === 'undefined') {
      toast('当前浏览器不支持系统通知', 'err');
      return;
    }
    try {
      const p = await Notification.requestPermission();
      setBrowserPerm(p);
      if (p === 'granted') {
        toast('已允许浏览器通知，可在“通知”页开启推送到系统', 'ok');
      } else {
        toast('未获得浏览器通知权限（站点通知仍会保留在“通知”页）', 'info');
      }
    } catch (e) {
      toast(`申请权限失败：${errorMessage(e)}`, 'err');
    }
  };

  const triggerBackup = async () => {
    setBusy('backup');
    try {
      const res = await apiPost<{ path?: string }>('/backup', {});
      toast(`已备份：${res.path ?? '完成'}`, 'ok');
      void backupsApi.reload();
    } catch (e) {
      toast(`备份失败：${errorMessage(e)}`, 'err');
    } finally {
      setBusy(null);
    }
  };

  const resumeSync = async () => {
    setBusy('resume');
    try {
      await apiPost('/sync/resume', {});
      toast('已清除凭证停用状态；请确认本机已更新 STEAMDT_API_KEY', 'ok');
      void reload();
    } catch (e) {
      toast(`恢复失败：${errorMessage(e)}`, 'err');
    } finally {
      setBusy(null);
    }
  };

  const syncNow = async (scope: string) => {
    setBusy(scope);
    try {
      const res = await apiPost<{ queued?: number; note?: string }>('/sync/refresh', { scope });
      toast(res.note ? res.note : `已入队（优先级 2），排队新增 ${res.queued ?? 0} 项；受每日/每分钟额度约束`, 'ok');
      void reload();
    } catch (e) {
      toast(`刷新失败：${errorMessage(e)}`, 'err');
    } finally {
      setBusy(null);
    }
  };

  if (loading && !data) return <Loading text="加载设置中…" />;
  if (error && !data) return <ErrorBox message={error} onRetry={reload} />;
  if (!data) return <EmptyState title="暂无设置" />;

  const ai = data.ai;
  const usage = data.usage ?? [];
  const sch = data.scheduler ?? {};

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 style={{ margin: 0 }}>设置</h2>
          <div className="muted">数据源、通知、信号参数、AI 预算与备份（密钥仅在本机配置）</div>
        </div>
        <button className="btn sm" onClick={reload}>刷新</button>
      </div>

      <div className="grid cols-2" style={{ marginBottom: 12 }}>
        {/* AI */}
        <div className="panel">
          <div className="row" style={{ marginBottom: 8 }}>
            <h3 style={{ margin: 0, flex: 1 }}>AI 助手（默认关闭）</h3>
            <span className={`badge ${ai.enabled ? 'up' : ''}`}>{ai.enabled ? (ai.paused ? '已启用 · 已暂停' : '已启用') : '已禁用'}</span>
          </div>
          <div className="kv">
            <div className="k">固定模型</div>
            <div>{ai.model}</div>
            <div className="k">本机密钥</div>
            <div>{ai.configured ? '已配置标准 API' : ai.token_plan ? 'Token Plan · OpenCode 交互复核' : '未配置标准 API'}</div>
            <div className="k">今日用量</div>
            <div>
              总计 {ai.used_today} / {ai.daily_limit}（日报预留 {ai.digest_reserve}，已用 {ai.digest_used_today}）
            </div>
            <div className="k">失败策略</div>
            <div>任何失败/超时/不合规/超限 → 自动降级为规则日报，不换模型、不重试付费通道</div>
          </div>
          <div className="muted small">按量 API 只在手动请求时调用，定时日报仅使用本地规则。</div>
          <div className="row wrap" style={{ marginTop: 10 }}>
            <button className="btn sm" disabled={busy !== null || ai.enabled || !ai.configured} onClick={() => toggleAi(true)} title={!ai.configured ? '需先配置标准 API' : undefined}>
              启用 AI
            </button>
            <button className="btn sm" disabled={busy !== null || !ai.enabled} onClick={() => toggleAi(false)}>
              禁用 AI
            </button>
            <button className="btn sm" disabled={busy !== null || !ai.enabled} onClick={() => togglePause(!ai.paused)}>
              {ai.paused ? '恢复 AI' : '暂停 AI'}
            </button>
            <button className="btn sm" disabled={busy !== null} onClick={runDigest}>生成今日日报</button>
            <button className="btn sm" disabled={busy !== null} onClick={runAnalyze}>立即分析信号</button>
          </div>
          {!ai.configured ? (
            <div className="muted" style={{ marginTop: 6, fontSize: 12 }}>
              {ai.token_plan && '当前套餐仅供 OpenCode 交互使用。到「查饰品」复制复核材料，粘贴给 DeepSeek 1214。'}网页直连需另配标准 API，可运行 scripts/setup-deepseek.bat 后重启服务并手动启用。
            </div>
          ) : null}
          {analyze ? (
            <div className="notice" style={{ marginTop: 10, whiteSpace: 'pre-wrap' }}>
              <div className="row" style={{ marginBottom: 4 }}>
                <strong style={{ flex: 1 }}>{analyze.mode === 'ai' ? 'AI 摘要' : '规则摘要（AI 未参与）'}</strong>
                <span className="badge">{analyze.status ?? ''}</span>
              </div>
              {analyze.content}
              {analyze.note ? <div className="muted" style={{ marginTop: 4 }}>{analyze.note}</div> : null}
            </div>
          ) : null}
        </div>

        {/* SteamDT / 数据源 */}
        <div className="panel">
          <h3 style={{ marginTop: 0 }}>SteamDT 数据源与额度</h3>
          <div className="kv">
            <div className="k">模式</div>
            <div>{data.steamdt.demo ? '演示模式（模拟数据，不访问外网）' : '正式模式'}</div>
            <div className="k">本机密钥</div>
            <div>{data.steamdt.configured ? '已配置 STEAMDT_API_KEY' : <span className="muted">未配置 STEAMDT_API_KEY</span>}</div>
            <div className="k">凭证状态</div>
            <div>{data.steamdt.auth_disabled ? <span className="badge up">已被上游拒绝 · 外部调用停用</span> : '正常/未拒绝'}</div>
            <div className="k">合并预算</div>
            <div>MCP 与开放平台共用同一额度：批量报价 ≤1 次/分钟、每批 ≤100 个名称；名录 ≤1 次/日；其余按窗口保守限流</div>
            <div className="k">429 / 配额</div>
            <div>进入窗口等待，不立即重试、不切换计费/调用通道；保留上次有效快照，陈旧时停止强建议与重复提醒</div>
            <div className="k">调度器</div>
            <div className="muted" style={{ wordBreak: 'break-all' }}>{JSON.stringify({ pending: sch.pending_count ?? sch.pending ?? 0, coverage: sch.coverage ?? null }).slice(0, 300)}</div>
          </div>
          <div className="row" style={{ marginTop: 10 }}>
            {data.steamdt.auth_disabled ? (
              <button className="btn sm" disabled={busy !== null} onClick={resumeSync}>确认已更新密钥，清除停用</button>
            ) : null}
            <button className="btn sm" disabled={busy !== null} onClick={() => syncNow('all')}>立即刷新（入队）</button>
            <button className="btn sm" disabled={busy !== null} onClick={() => syncNow('catalog')}>刷新名录</button>
          </div>
          <div className="muted" style={{ marginTop: 8, fontSize: 12 }}>
            行情字段未返回币种时按人民币（假定）处理并标注 <code>currency_assumed</code>；手续费未知时快速变现按税前展示；无成交量字段，信号不把价格变动表述为“放量”。
            真实联调请本人在本机有密钥时执行：<code>..\.venv\Scripts\python.exe -m cs2radar.adapters.steamdt_verify</code>（输出脱敏，无密钥不联网）。
          </div>
          <div className="muted" style={{ marginTop: 6, fontSize: 12 }}>
            通过 <a href="/import">导入库存</a> 读取 Steam 公开仓库。确认变更后，SteamDT 自动刷新行情。
          </div>
        </div>
      </div>

      <div className="grid cols-2" style={{ marginBottom: 12 }}>
        {/* 通知 */}
        <div className="panel">
          <h3 style={{ marginTop: 0 }}>通知与日报</h3>
          <div className="kv">
            <div className="k">站内通知</div>
            <div>默认开启：首次事件、方向反转、风险升级立即生成；同一标的+方向 60 分钟冷却，升级可绕过</div>
            <div className="k">浏览器通知</div>
            <div>
              {browserPerm === 'granted' ? '已授权' : browserPerm === 'denied' ? '已被浏览器拒绝' : browserPerm === 'unsupported' ? '不支持' : '未授权'}
              {' '}
              <button className="btn sm" onClick={requestBrowserPerm} type="button">申请权限</button>
              <span className="muted">（授权后还需在“通知”页主动开启推送开关）</span>
            </div>
            <div className="k">日报</div>
            <div>每日北京时间 20:00 生成；宕机后仅补最新一份；同日幂等；AI 关闭时生成规则版脱敏摘要</div>
          </div>
          <div className="row" style={{ marginTop: 10, gap: 8 }}>
            <span>同标的同方向冷却（分钟）</span>
            <input className="input" style={{ width: 90 }} inputMode="numeric" value={cooldown} onChange={(e) => setCooldown(e.target.value)} aria-label="冷却分钟" />
            <button className="btn sm" disabled={busy !== null} onClick={saveCooldown}>保存冷却</button>
          </div>
        </div>

        {/* 刷新间隔 */}
        <div className="panel">
          <h3 style={{ marginTop: 0 }}>刷新间隔（秒）</h3>
          {REFRESH_KEYS.map(({ key, label, min, max }) => (
            <div className="row" key={key} style={{ gap: 8, marginBottom: 6 }}>
              <span style={{ flex: 1 }}>{label}</span>
              <input
                className="input"
                style={{ width: 100 }}
                inputMode="numeric"
                value={refresh[key] ?? ''}
                onChange={(e) => setRefresh((s) => ({ ...s, [key]: e.target.value }))}
                aria-label={label}
              />
              <span className="muted" style={{ fontSize: 12 }}>{min}–{max}</span>
            </div>
          ))}
          <button className="btn sm" disabled={busy !== null} onClick={saveRefresh}>保存刷新间隔</button>
          <div className="muted" style={{ marginTop: 6, fontSize: 12 }}>实际刷新受 SteamDT 额度约束，按批次轮转，不承诺全市场实时。</div>
        </div>
      </div>

      <div className="grid cols-2" style={{ marginBottom: 12 }}>
        {/* 手续费 */}
        <div className="panel">
          <h3 style={{ marginTop: 0 }}>平台手续费率（可选）</h3>
          <div className="muted" style={{ marginBottom: 8, fontSize: 12 }}>留空 = 未知：快速变现按税前展示且标注手续费未知。格式为 0–1 小数，例如 0.025 表示 2.5%。</div>
          {FEE_KEYS.map(({ key, label }) => (
            <div className="row" key={key} style={{ gap: 8, marginBottom: 6 }}>
              <span style={{ flex: 1 }}>{label}</span>
              <input
                className="input"
                style={{ width: 120 }}
                placeholder="未知"
                value={fees[key] ?? ''}
                onChange={(e) => setFees((s) => ({ ...s, [key]: e.target.value }))}
                aria-label={`${label} 手续费率`}
              />
            </div>
          ))}
          <button className="btn sm" disabled={busy !== null} onClick={saveFees}>保存费率</button>
        </div>

        {/* 信号参数 */}
        <div className="panel">
          <div className="row" style={{ marginBottom: 6 }}>
            <h3 style={{ margin: 0, flex: 1 }}>信号参数</h3>
            <span className="badge">{data.rule_version}</span>
          </div>
          {PARAM_LABELS.map((p) => (
            <div className="row" key={`${p.group}.${p.key}`} style={{ gap: 8, marginBottom: 6 }}>
              <span style={{ flex: 1 }}>{p.label}</span>
              <input
                className="input"
                type="number"
                step={p.step}
                style={{ width: 110 }}
                value={getParam(params, p.group, p.key)}
                onChange={(e) => {
                  const n = Number(e.target.value);
                  setParams((s) => ({ ...s, [p.group]: { ...(s[p.group] ?? {}), [p.key]: Number.isFinite(n) ? n : 0 } }));
                }}
                aria-label={p.label}
              />
            </div>
          ))}
          <div className="row" style={{ gap: 8 }}>
            <button className="btn sm" disabled={busy !== null} onClick={saveParams}>保存信号参数（更新规则版本）</button>
            <button className="btn sm ghost" disabled={busy !== null} onClick={resetParams}>恢复默认</button>
          </div>
          <div className="muted" style={{ marginTop: 6, fontSize: 12 }}>修改参数会改变规则版本号（写入每条信号的 rule_version），历史回放按当前参数重新计算。</div>
        </div>
      </div>

      {/* AI 用量 */}
      <div className="panel" style={{ marginBottom: 12 }}>
        <h3 style={{ marginTop: 0 }}>AI 用量记录（最近 {usage.length} 条）</h3>
        {usage.length === 0 ? (
          <div className="muted">暂无 AI 调用记录（默认关闭；未配置密钥或未启用时不会产生任何调用）。</div>
        ) : (
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr><th>时间</th><th>类型</th><th>状态</th><th>模型</th><th>输入字符</th><th>输出字符</th><th>说明</th></tr>
              </thead>
              <tbody>
                {usage.map((u, i) => (
                  <tr key={u.id ?? i}>
                    <td>{fmtShortTime(u.created_at ?? u.at)}\n</td>
                    <td>{u.kind}</td>
                    <td><span className="badge">{u.status}</span></td>
                    <td>{u.model}</td>
                    <td>{u.prompt_chars ?? '-'}</td>
                    <td>{u.output_chars ?? '-'}</td>
                    <td className="muted">{(u.note ?? u.error_kind ?? '').toString().slice(0, 80)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* 备份 */}
      <div className="panel">
        <div className="row" style={{ marginBottom: 8 }}>
          <h3 style={{ margin: 0, flex: 1 }}>数据备份</h3>
          <button className="btn sm" disabled={busy !== null} onClick={triggerBackup}>立即备份当前库</button>
        </div>
        <div className="muted" style={{ marginBottom: 8, fontSize: 12 }}>
          使用 SQLite 在线备份 API 写入 <code>backups/</code> 目录（正式库与演示库文件名前缀不同）。恢复必须在停止服务后使用 CLI：
          <code> ..\.venv\Scripts\python.exe -m cs2radar.cli restore backups\xxx.db --yes</code>，详见 <code>docs/BACKUP_RESTORE.md</code>。
        </div>
        {backupsApi.data?.items?.length ? (
          <div className="table-wrap">
            <table className="data">
              <thead><tr><th>文件</th><th>大小</th><th>时间</th></tr></thead>
              <tbody>
                {backupsApi.data.items.map((b) => (
                  <tr key={b.name}>
                    <td><code>{b.path}</code></td>
                    <td>{(b.bytes / 1024).toFixed(1)} KB</td>
                    <td>{fmtTime(b.modified_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="muted">尚未创建备份。</div>
        )}
      </div>
    </div>
  );
}
