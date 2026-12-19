import { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiGet, apiPatch, apiPost, errorMessage } from '../api/client';
import { DirectionBadge } from '../components/common/SignalKit';
import {
  Drawer,
  EmptyState,
  ErrorBox,
  Loading,
  Seg,
  useApi,
  useCopy,
  useInterval,
  useToast,
} from '../components/common/Ui';
import { DemoNote } from '../components/market/shared';
import { fmtTime } from '../lib/format';

interface NotifEvidence {
  signal_id?: string | null;
  signal_type?: string | null;
  rule_version?: string | null;
  metrics?: Record<string, unknown> | null;
  counter_evidence?: string[] | null;
  risks?: string[] | null;
  relation?: string | null;
}

interface NotifItem {
  id: string;
  created_at: string;
  kind: string;
  subject: string;
  direction: string;
  title: string;
  body: string;
  evidence?: NotifEvidence | null;
  read_at: string | null;
  notified_browser?: boolean;
}

interface NotifView {
  items: NotifItem[];
  total?: number;
  unread?: number;
  demo?: boolean;
}

interface SettingsLite {
  notifications?: { browser?: boolean; cooldown_minutes?: number };
  demo?: boolean;
}

interface ReportListItem {
  id?: string;
  business_date: string;
  created_at?: string | null;
  mode?: string | null;
  title?: string | null;
  kind?: string | null;
  content?: string | null;
}

interface ReportsView {
  items: ReportListItem[];
  total?: number;
  demo?: boolean;
}

interface ReportDetail {
  id?: string;
  business_date?: string;
  created_at?: string | null;
  mode?: string | null;
  title?: string | null;
  content?: string | null;
  copyable_summary?: string | null;
  summary?: unknown;
  signals?: unknown;
  demo?: boolean;
}

const LAST_SEEN_KEY = 'cs2radar_last_seen_notif';
const NOTIFICATION_HISTORY_SLOT = 'cs2radar_popped_notif_ids';

function readPopped(): Set<string> {
  try {
    const raw = localStorage.getItem(NOTIFICATION_HISTORY_SLOT);
    if (!raw) return new Set();
    const arr = JSON.parse(raw) as unknown;
    if (!Array.isArray(arr)) return new Set();
    return new Set(arr.filter((x): x is string => typeof x === 'string'));
  } catch {
    return new Set();
  }
}

function writePopped(ids: Set<string>) {
  try {
    localStorage.setItem(NOTIFICATION_HISTORY_SLOT, JSON.stringify(Array.from(ids).slice(-80)));
  } catch {
    /* ignore quota */
  }
}

function modeLabel(mode: string | null | undefined): string {
  if (mode === 'ai') return 'AI 辅助';
  if (mode === 'rules') return '规则版（AI 未参与）';
  return mode || '—';
}

function reportTitle(r: ReportListItem): string {
  if (r.title) return r.title;
  const first = (r.content ?? '')
    .split('\n')
    .map((s) => s.trim())
    .find(Boolean);
  return first || `日报 ${r.business_date}`;
}

export default function NotificationsPage() {
  const toast = useToast();
  const copy = useCopy();
  const [unreadOnly, setUnreadOnly] = useState<'all' | 'unread'>('all');
  const [busy, setBusy] = useState(false);
  const [reportDate, setReportDate] = useState<string | null>(null);
  const [report, setReport] = useState<ReportDetail | null>(null);
  const [reportLoading, setReportLoading] = useState(false);
  const [reportError, setReportError] = useState<string | null>(null);
  const lastSeenRef = useRef<string | null>(
    (() => {
      try {
        return localStorage.getItem(LAST_SEEN_KEY);
      } catch {
        return null;
      }
    })(),
  );
  const poppedRef = useRef<Set<string>>(readPopped());
  const primedRef = useRef(false);

  const notifPath = unreadOnly === 'unread' ? '/notifications?unread=1&limit=100' : '/notifications?limit=100';
  const notifApi = useApi<NotifView>(notifPath);
  const settingsApi = useApi<SettingsLite>('/settings');
  const reportsApi = useApi<ReportsView>('/reports');

  useInterval(() => {
    void notifApi.reload();
  }, 20000);

  const browserOn = Boolean(settingsApi.data?.notifications?.browser);
  const permission =
    typeof Notification === 'undefined' ? 'unsupported' : Notification.permission;

  useEffect(() => {
    const items = notifApi.data?.items ?? [];
    if (!notifApi.data) return;
    const latest = items[0];
    if (!latest) return;

    const persistSeen = (id: string) => {
      lastSeenRef.current = id;
      try {
        localStorage.setItem(LAST_SEEN_KEY, id);
      } catch {
        /* ignore */
      }
    };

    const firstVisit = !primedRef.current && !lastSeenRef.current;
    primedRef.current = true;
    if (firstVisit) {
      persistSeen(latest.id);
      return;
    }

    if (!browserOn || permission !== 'granted') {
      persistSeen(latest.id);
      return;
    }

    const candidate = items.find((n) => !n.read_at && n.notified_browser === false);
    if (!candidate) {
      persistSeen(latest.id);
      return;
    }
    if (candidate.id === lastSeenRef.current || poppedRef.current.has(candidate.id)) {
      persistSeen(latest.id);
      return;
    }

    try {
      new Notification(`CS2Radar · ${candidate.title}`, {
        body: candidate.body,
        tag: candidate.id,
      });
      poppedRef.current.add(candidate.id);
      writePopped(poppedRef.current);
    } catch {
      /* 浏览器通知不可用时静默 */
    }
    persistSeen(latest.id);
  }, [notifApi.data, browserOn, permission]);

  const toggleBrowser = async () => {
    if (browserOn) {
      setBusy(true);
      try {
        await apiPatch('/settings', { notifications: { browser: false } });
        toast('已关闭浏览器通知', 'ok');
        await settingsApi.reload();
      } catch (e) {
        toast(errorMessage(e), 'err');
      } finally {
        setBusy(false);
      }
      return;
    }
    if (typeof Notification === 'undefined') {
      toast('当前浏览器不支持系统通知', 'err');
      return;
    }
    let perm = Notification.permission;
    if (perm !== 'granted') {
      try {
        perm = await Notification.requestPermission();
      } catch (e) {
        toast(`申请权限失败：${errorMessage(e)}`, 'err');
        return;
      }
    }
    if (perm === 'denied') {
      toast('浏览器已拒绝通知权限，无法弹窗', 'err');
      return;
    }
    if (perm !== 'granted') {
      toast('未获得浏览器通知权限', 'info');
      return;
    }
    setBusy(true);
    try {
      await apiPatch('/settings', { notifications: { browser: true } });
      toast('已启用浏览器通知', 'ok');
      await settingsApi.reload();
    } catch (e) {
      toast(errorMessage(e), 'err');
    } finally {
      setBusy(false);
    }
  };

  const markRead = async (id: string) => {
    setBusy(true);
    try {
      await apiPost(`/notifications/${encodeURIComponent(id)}/read`, {});
      await notifApi.reload();
    } catch (e) {
      toast(errorMessage(e), 'err');
    } finally {
      setBusy(false);
    }
  };

  const markAll = async () => {
    setBusy(true);
    try {
      await apiPost('/notifications/read-all', {});
      toast('已全部标为已读', 'ok');
      await notifApi.reload();
    } catch (e) {
      toast(errorMessage(e), 'err');
    } finally {
      setBusy(false);
    }
  };

  const openReport = async (day: string) => {
    setReportDate(day);
    setReport(null);
    setReportError(null);
    setReportLoading(true);
    try {
      const d = await apiGet<ReportDetail>(`/reports/${encodeURIComponent(day)}`);
      setReport(d);
    } catch (e) {
      setReportError(errorMessage(e));
    } finally {
      setReportLoading(false);
    }
  };

  const generateToday = async () => {
    setBusy(true);
    try {
      await apiPost('/reports/generate', {});
      toast('今日日报已生成或已存在（同日幂等）', 'ok');
      await reportsApi.reload();
    } catch (e) {
      toast(errorMessage(e), 'err');
    } finally {
      setBusy(false);
    }
  };

  const reports = useMemo(() => {
    const items = [...(reportsApi.data?.items ?? [])];
    items.sort((a, b) => String(b.business_date).localeCompare(String(a.business_date)));
    return items;
  }, [reportsApi.data]);

  const loading = (notifApi.loading && !notifApi.data) || (settingsApi.loading && !settingsApi.data);
  if (loading) return <Loading text="加载通知与日报…" />;

  const items = notifApi.data?.items ?? [];
  const unread = notifApi.data?.unread ?? items.filter((n) => !n.read_at).length;

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>通知与日报</h1>
          <div className="sub">站内提醒、浏览器通知与规则/AI 日报</div>
        </div>
        <button
          className="btn sm"
          type="button"
          onClick={() => {
            void notifApi.reload();
            void reportsApi.reload();
            void settingsApi.reload();
          }}
        >
          刷新
        </button>
      </div>

      <ErrorBox message={notifApi.error} onRetry={notifApi.reload} />
      <ErrorBox message={settingsApi.error} onRetry={settingsApi.reload} />
      <DemoNote demo={notifApi.data?.demo || reportsApi.data?.demo} />

      <div className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-title">浏览器通知</div>
        <div className="notice" style={{ marginBottom: 8 }}>
          站内通知默认开启；浏览器通知需主动授权；仅在页面打开时推送新通知（显示未读/最新一条）。
        </div>
        <div className="row wrap">
          <span className={`badge ${browserOn ? 'accent' : ''}`}>{browserOn ? '推送已开启' : '推送未开启'}</span>
          <span className="muted small">
            权限：
            {permission === 'granted'
              ? '已授权'
              : permission === 'denied'
                ? '已拒绝'
                : permission === 'unsupported'
                  ? '不支持'
                  : '未授权'}
          </span>
          <button className="btn sm" type="button" disabled={busy} onClick={() => void toggleBrowser()}>
            {browserOn ? '关闭浏览器通知' : '启用浏览器通知'}
          </button>
        </div>
      </div>

      <div className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-title">
          <span>
            通知列表
            {unread > 0 ? (
              <span className="badge up" style={{ marginLeft: 8 }}>
                未读 {unread}
              </span>
            ) : null}
          </span>
          <div className="row wrap">
            <Seg
              value={unreadOnly}
              options={[
                { value: 'all', label: '全部' },
                { value: 'unread', label: '未读' },
              ]}
              onChange={setUnreadOnly}
            />
            <button className="btn sm" type="button" disabled={busy || unread === 0} onClick={() => void markAll()}>
              全部已读
            </button>
          </div>
        </div>

        {items.length === 0 && !notifApi.error ? (
          <EmptyState title="暂无通知">
            暂无通知：首次出现信号/方向反转/风险升级时生成；数据陈旧时停止重复提醒。
          </EmptyState>
        ) : null}

        {items.length > 0 ? (
          <div className="grid" style={{ gap: 8 }}>
            {items.map((n) => {
              const unreadItem = !n.read_at;
              const signalId = n.evidence?.signal_id;
              return (
                <div className="panel" key={n.id} style={{ background: 'var(--bg-elev-2)' }}>
                  <div className="row wrap" style={{ gap: 8 }}>
                    {unreadItem ? <span className="dot stale" title="未读" /> : null}
                    <span className={`badge ${n.kind === 'escalation' ? 'up' : 'accent'}`}>
                      {n.kind === 'escalation' ? '风险升级' : n.kind === 'signal' ? '信号' : n.kind}
                    </span>
                    <DirectionBadge direction={n.direction} />
                    <strong style={{ fontWeight: unreadItem ? 700 : 500 }}>{n.title}</strong>
                    <span className="spacer" />
                    <span className="muted small nowrap">{fmtTime(n.created_at)}</span>
                  </div>
                  <div className="small" style={{ marginTop: 6, fontWeight: unreadItem ? 600 : 400 }}>
                    {n.body}
                  </div>
                  <div className="row wrap small muted" style={{ marginTop: 6, gap: 10 }}>
                    <span>对象 {n.subject || '—'}</span>
                    {signalId ? (
                      <Link to={`/signals?id=${encodeURIComponent(signalId)}`}>查看信号证据</Link>
                    ) : null}
                  </div>
                  {unreadItem ? (
                    <div style={{ marginTop: 8 }}>
                      <button className="btn sm" type="button" disabled={busy} onClick={() => void markRead(n.id)}>
                        标记已读
                      </button>
                    </div>
                  ) : (
                    <div className="muted small" style={{ marginTop: 6 }}>
                      已读 {fmtTime(n.read_at)}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        ) : null}
      </div>

      <div className="panel">
        <div className="panel-title">
          <span>日报</span>
          <button className="btn sm primary" type="button" disabled={busy} onClick={() => void generateToday()}>
            生成今日日报
          </button>
        </div>
        <div className="notice" style={{ marginBottom: 10 }}>
          每日北京时间 20:00 自动生成；宕机仅补最新一份；同日幂等；AI 默认关闭，任何失败自动降级规则版。
        </div>
        <ErrorBox message={reportsApi.error} onRetry={reportsApi.reload} />
        {reportsApi.loading && !reportsApi.data ? <Loading text="加载日报列表…" /> : null}
        {reports.length === 0 && !reportsApi.error && !reportsApi.loading ? (
          <EmptyState title="暂无日报">可点击「生成今日日报」。无 AI 时将生成规则版脱敏摘要。</EmptyState>
        ) : null}
        {reports.length > 0 ? (
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr>
                  <th>业务日</th>
                  <th>创建时间</th>
                  <th>模式</th>
                  <th>标题</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {reports.map((r) => (
                  <tr key={r.business_date}>
                    <td className="mono">{r.business_date}</td>
                    <td className="nowrap">{fmtTime(r.created_at)}</td>
                    <td>
                      {modeLabel(r.mode)}
                      {r.mode === 'rules' ? (
                        <span className="badge warn" style={{ marginLeft: 6 }}>
                          规则日报（AI 关闭/未配置/降级）
                        </span>
                      ) : null}
                    </td>
                    <td className="ellipsis" title={reportTitle(r)}>
                      {reportTitle(r)}
                    </td>
                    <td>
                      <button className="btn sm" type="button" onClick={() => void openReport(r.business_date)}>
                        查看
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </div>

      {reportDate ? (
        <Drawer
          onClose={() => {
            setReportDate(null);
            setReport(null);
            setReportError(null);
          }}
        >
          <h2 style={{ fontSize: 16, marginBottom: 8 }}>日报 {reportDate}</h2>
          {reportLoading ? <Loading text="加载日报详情…" /> : null}
          {reportError ? <EmptyState title="无法加载日报">{reportError}</EmptyState> : null}
          {report ? (
            <div>
              <div className="row wrap" style={{ marginBottom: 8, gap: 6 }}>
                <span className="badge">{modeLabel(report.mode)}</span>
                {report.mode === 'rules' ? (
                  <span className="badge warn">规则日报（AI 关闭/未配置/降级）</span>
                ) : null}
                <span className="muted small">{fmtTime(report.created_at)}</span>
              </div>
              <div className="row" style={{ marginBottom: 8 }}>
                <button
                  className="btn sm"
                  type="button"
                  onClick={() => void copy(report.copyable_summary ?? report.content ?? '', '已复制脱敏摘要')}
                >
                  复制脱敏摘要
                </button>
              </div>
              <div className="notice" style={{ whiteSpace: 'pre-wrap' }}>
                {report.content || '（无正文）'}
              </div>
            </div>
          ) : null}
        </Drawer>
      ) : null}
    </div>
  );
}
