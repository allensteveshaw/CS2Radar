import { useMemo, useState } from 'react';
import SteamImport from '../components/holdings/SteamImport';
import { Link } from 'react-router-dom';
import { apiPost, errorMessage } from '../api/client';
import { Seg, useToast } from '../components/common/Ui';
import { newRequestId } from '../components/holdings/labels';

type ImportMode = 'snapshot' | 'incremental';

interface Issue {
  line?: number | null;
  field?: string | null;
  message?: string;
}

interface PreviewRow {
  item_id?: string;
  asset_id?: string | null;
  market_hash_name?: string;
  quantity?: number;
  acquired_price_cents?: number | null;
  changes?: Record<string, unknown>;
}

interface PreviewBody {
  mode: ImportMode | string;
  added: PreviewRow[];
  removed: PreviewRow[];
  changed: PreviewRow[];
  unchanged_count: number;
  errors: Issue[];
  warnings: Issue[];
  needs_clear_confirm: boolean;
  can_confirm: boolean;
  summary: {
    added?: number;
    removed?: number;
    changed?: number;
    unchanged?: number;
    error_count?: number;
  };
}

interface PreviewResponse {
  preview: PreviewBody;
  parsed_rows: number;
  errors: Issue[];
  warnings: Issue[];
  demo?: boolean;
}

interface ConfirmResponse {
  import_id?: string;
  applied?: boolean;
  replayed?: boolean;
  added?: number;
  removed?: number;
  changed?: number;
  events?: unknown[];
  reason?: string;
  demo?: boolean;
}

const MAX_BYTES = 2 * 1024 * 1024;
const MAX_LINES = 5000;

function issueText(it: Issue): string {
  const line = it.line === null || it.line === undefined ? '—' : String(it.line);
  const field = it.field ? it.field : '—';
  return `第 ${line} 行 · ${field} · ${it.message ?? '未知错误'}`;
}

function rowLabel(row: PreviewRow): string {
  const name = row.market_hash_name ?? '未命名';
  const id = row.asset_id ?? row.item_id ?? '—';
  const qty = row.quantity === undefined ? '' : ` ×${row.quantity}`;
  return `${name}${qty} · ${id}`;
}

export default function ImportPage() {
  const toast = useToast();
  const [mode, setMode] = useState<ImportMode>('snapshot');
  const [csv, setCsv] = useState('');
  const [fileName, setFileName] = useState<string | null>(null);
  const [requestId, setRequestId] = useState(() => newRequestId());
  const [previewed, setPreviewed] = useState(false);
  const [preview, setPreview] = useState<PreviewResponse | null>(null);
  const [busy, setBusy] = useState<'preview' | 'confirm' | null>(null);
  const [localErr, setLocalErr] = useState<string | null>(null);
  const [result, setResult] = useState<ConfirmResponse | null>(null);

  const stats = useMemo(() => {
    const bytes = new TextEncoder().encode(csv).length;
    const lines = csv === '' ? 0 : csv.split(/\r\n|\n|\r/).length;
    return { bytes, lines, chars: csv.length };
  }, [csv]);

  const resetPreview = () => {
    setPreviewed(false);
    setPreview(null);
    setResult(null);
    setRequestId(newRequestId());
  };

  const onCsvChange = (text: string) => {
    setCsv(text);
    setLocalErr(null);
    resetPreview();
  };

  const onModeChange = (next: ImportMode) => {
    setMode(next);
    resetPreview();
  };

  const onFile = async (file: File | undefined) => {
    if (!file) return;
    try {
      const text = await file.text();
      setFileName(file.name);
      onCsvChange(text);
    } catch {
      setLocalErr('读取文件失败，请确认文件为 UTF-8 文本');
    }
  };

  const validateLocal = (): string | null => {
    if (!csv.trim()) return '请先粘贴或上传 CSV';
    if (stats.bytes > MAX_BYTES) return 'CSV 超过 2MB 限制';
    if (stats.lines > MAX_LINES) return 'CSV 超过 5000 行限制';
    return null;
  };

  const runPreview = async () => {
    const msg = validateLocal();
    if (msg) {
      setLocalErr(msg);
      toast(msg, 'err');
      return;
    }
    setBusy('preview');
    setLocalErr(null);
    setResult(null);
    try {
      const res = await apiPost<PreviewResponse>('/inventory/import/preview', { csv, mode });
      setPreview(res);
      setPreviewed(true);
      toast('预览完成，请核对变更后再确认导入', 'ok');
    } catch (e) {
      setPreviewed(false);
      setPreview(null);
      setLocalErr(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  const p = preview?.preview;
  const errors = p?.errors?.length ? p.errors : preview?.errors ?? [];
  const warnings = [...(p?.warnings ?? []), ...(preview?.warnings ?? [])].filter(
    (w, i, arr) => arr.findIndex((x) => x.line === w.line && x.field === w.field && x.message === w.message) === i,
  );
  const hasErrors = errors.length > 0;
  const canClickConfirm =
    previewed &&
    !!p &&
    !hasErrors &&
    (p.can_confirm || p.needs_clear_confirm);

  const runConfirm = async () => {
    if (!previewed || !p) {
      toast('请先预览再确认导入', 'err');
      return;
    }
    if (!canClickConfirm) {
      toast(hasErrors ? '存在行错误，无法确认导入' : '当前预览不可确认', 'err');
      return;
    }
    let confirmClear = false;
    if (p.needs_clear_confirm) {
      if (!window.confirm('空快照将清空当前全部持仓，确认？')) return;
      confirmClear = true;
    }
    setBusy('confirm');
    setLocalErr(null);
    try {
      const res = await apiPost<ConfirmResponse>('/inventory/import/confirm', {
        csv,
        mode,
        confirm: true,
        confirm_clear: confirmClear,
        request_id: requestId,
      });
      setResult(res);
      if (res.applied) {
        toast(res.replayed ? '该请求已处理过，返回上次导入结果' : '导入已生效', 'ok');
      } else {
        const reason =
          res.reason === 'empty_snapshot_requires_clear_confirm'
            ? '空快照需要明确确认清空'
            : res.reason === 'has_errors'
              ? '存在错误，导入未生效'
              : res.reason ?? '导入未生效';
        setLocalErr(reason);
        toast(reason, 'err');
      }
    } catch (e) {
      setLocalErr(errorMessage(e));
      toast(`导入失败：${errorMessage(e)}`, 'err');
    } finally {
      setBusy(null);
    }
  };

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>导入库存</h1>
          <div className="sub">从 Steam 或 CSV 更新持仓</div>
        </div>
        <div className="row wrap">
          <a className="btn sm" href="/api/inventory/template" download="cs2radar-inventory-template.csv">
            下载模板
          </a>
          <Link className="btn sm" to="/holdings">
            查看仓库
          </Link>
        </div>
      </div>

      <SteamImport />
      <details>
      <summary style={{cursor:'pointer', fontSize:16, marginBottom:12}}>从 CSV 导入库存</summary>

      <div className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-title">导入模式</div>
        <Seg
          value={mode}
          options={[
            { value: 'snapshot', label: '完整快照' },
            { value: 'incremental', label: '增量更新' },
          ]}
          onChange={onModeChange}
        />
        <div className="muted small" style={{ marginTop: 8 }}>
          {mode === 'snapshot'
            ? '完整快照：以文件为准，未列出的持仓将被移除。空快照需二次确认才会清空。'
            : '增量：只新增/更新文件中的项目，不删除未见项。'}
        </div>
      </div>

      <div className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-title">CSV 内容</div>
        <div className="row wrap" style={{ marginBottom: 8 }}>
          <input
            type="file"
            accept=".csv,text/csv"
            onChange={(e) => void onFile(e.target.files?.[0])}
            aria-label="上传 CSV 文件"
          />
          {fileName ? <span className="muted small">已选择 {fileName}</span> : null}
        </div>
        <textarea
          className="textarea"
          rows={12}
          placeholder="也可在此粘贴 CSV 文本"
          value={csv}
          onChange={(e) => {
            setFileName(null);
            onCsvChange(e.target.value);
          }}
        />
        <div className="muted small" style={{ marginTop: 6 }}>
          {stats.lines} 行 · {stats.chars} 字 · {stats.bytes} 字节（上限 2MB / 5000 行）
        </div>
        <div className="row wrap" style={{ marginTop: 10 }}>
          <button className="btn primary" disabled={busy !== null} onClick={() => void runPreview()}>
            {busy === 'preview' ? '预览中…' : '预览'}
          </button>
          <button className="btn" disabled={busy !== null || !canClickConfirm} onClick={() => void runConfirm()}>
            {busy === 'confirm' ? '导入中…' : '确认导入'}
          </button>
        </div>
        {!previewed ? <div className="muted small" style={{ marginTop: 6 }}>确认导入前须先预览。</div> : null}
        {previewed && p && !canClickConfirm ? (
          <div className="notice warn" style={{ marginTop: 8 }}>
            {hasErrors ? '存在行错误，确认按钮已禁用。' : '当前预览不可确认。'}
          </div>
        ) : null}
        {localErr ? <div className="notice err" style={{ marginTop: 8 }}>{localErr}</div> : null}
      </div>

      {p ? (
        <div className="panel" style={{ marginBottom: 12 }}>
          <div className="panel-title">预览结果</div>
          <div className="row wrap" style={{ marginBottom: 8 }}>
            <span className="badge">新增 {p.summary?.added ?? p.added.length}</span>
            <span className="badge">移除 {p.summary?.removed ?? p.removed.length}</span>
            <span className="badge">变更 {p.summary?.changed ?? p.changed.length}</span>
            <span className="badge">未变 {p.summary?.unchanged ?? p.unchanged_count}</span>
            <span className="badge">解析行 {preview?.parsed_rows ?? 0}</span>
          </div>
          {p.needs_clear_confirm ? (
            <div className="notice warn" style={{ marginBottom: 8 }}>
              空快照将清空当前全部持仓，确认导入时会再次询问。
            </div>
          ) : null}
          {errors.length > 0 ? (
            <div style={{ marginBottom: 8 }}>
              <div className="panel-title">错误</div>
              {errors.map((it, i) => (
                <div key={`e-${i}`} className="notice err" style={{ marginBottom: 4 }}>
                  {issueText(it)}
                </div>
              ))}
            </div>
          ) : null}
          {warnings.length > 0 ? (
            <div style={{ marginBottom: 8 }}>
              <div className="panel-title">警告</div>
              {warnings.map((it, i) => (
                <div key={`w-${i}`} className="notice warn" style={{ marginBottom: 4 }}>
                  {issueText(it)}
                </div>
              ))}
            </div>
          ) : null}
          <PreviewList title="将新增" rows={p.added} />
          <PreviewList title="将移除" rows={p.removed} />
          <PreviewList title="将变更" rows={p.changed} />
        </div>
      ) : null}

      {result?.applied ? (
        <div className="notice ok">
          导入完成：新增 {result.added ?? 0}，移除 {result.removed ?? 0}，变更 {result.changed ?? 0}，事件{' '}
          {Array.isArray(result.events) ? result.events.length : 0} 条。
          <Link to="/holdings"> 查看仓库</Link>
        </div>
      ) : null}
      </details>
    </div>
  );
}

function PreviewList({ title, rows }: { title: string; rows: PreviewRow[] }) {
  if (!rows.length) return null;
  return (
    <div style={{ marginBottom: 8 }}>
      <div className="panel-title">{title}（{rows.length}）</div>
      <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>
        {rows.slice(0, 30).map((row, i) => (
          <li key={`${row.item_id ?? i}`}>{rowLabel(row)}</li>
        ))}
      </ul>
      {rows.length > 30 ? <div className="muted small">仅展示前 30 条</div> : null}
    </div>
  );
}
