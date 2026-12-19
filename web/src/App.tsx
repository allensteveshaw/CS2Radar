import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, Navigate, NavLink, Route, Routes, useLocation } from 'react-router-dom';
import { apiGet, apiPost } from './api/client';
import { ToastProvider, useToast } from './components/common/Ui';
import { fmtAge, fmtShortTime } from './lib/format';
import OverviewPage from './pages/OverviewPage';
import HoldingsPage from './pages/HoldingsPage';
import HoldingDetailPage from './pages/HoldingDetailPage';
import ImportPage from './pages/ImportPage';
import MarketPage from './pages/MarketPage';
import { ItemLookup } from './components/market/ItemLookup';
import WatchlistPage from './pages/WatchlistPage';
import DiscoverPage from './pages/DiscoverPage';
import SignalsPage from './pages/SignalsPage';
import NotificationsPage from './pages/NotificationsPage';
import SettingsPage from './pages/SettingsPage';

interface Bootstrap {
  first_run: boolean;
  demo: boolean;
  steamdt: {
    configured: boolean;
    enabled?: boolean;
    auth_disabled: boolean;
    last_success_at: string | null;
    degraded?: string[];
  };
  ai: { enabled: boolean; configured: boolean; model: string };
  inventory: { count: number; total_quantity: number; source: string };
  steam_coverage?: { visible: number; reported: number; missing: number };
  buff_pending?: number;
  price_quotes_count: number;
  scheduler?: Record<string, unknown>;
}

interface LiveSnapshot {
  as_of?: string;
  freshness?: { status?: string; last_sync_at?: string | null; quote_latest_at?: string | null; stale?: boolean };
  holdings?: { market_value_cents?: number | null; count?: number };
  unread?: number;
}

const NAV = [
  { to: '/', label: '总览', ico: '◎', end: true },
  { to: '/holdings', label: '仓库', ico: '▤' },
  { to: '/market', label: '大盘', ico: '↗' },
  { to: '/research', label: '查饰品', ico: '⌕' },
  { to: '/watchlist', label: '自选', ico: '☆' },
  { to: '/discover', label: '发现', ico: '⌕' },
  { to: '/signals', label: '信号', ico: '⚡' },
  { to: '/notifications', label: '通知', ico: '🔔' },
  { to: '/settings', label: '设置', ico: '⚙' },
];

function Shell() {
  const location = useLocation();
  const toast = useToast();
  const [boot, setBoot] = useState<Bootstrap | null>(null);
  const [live, setLive] = useState<LiveSnapshot | null>(null);
  const [connOk, setConnOk] = useState(true);
  const [switching, setSwitching] = useState(false);
  const esRef = useRef<EventSource | null>(null);

  const loadBoot = useCallback(async () => {
    try {
      setBoot(await apiGet<Bootstrap>('/bootstrap'));
      setConnOk(true);
    } catch {
      setConnOk(false);
    }
  }, []);

  useEffect(() => {
    void loadBoot();
  }, [loadBoot, location.pathname]);

  // SSE 轻量快照；失败回退 15s 轮询
  useEffect(() => {
    let stopped = false;
    let pollId: number | null = null;
    const startPolling = () => {
      if (pollId !== null) return;
      const poll = async () => {
        try {
          const d = await apiGet<LiveSnapshot>('/live');
          setLive(d);
          setConnOk(true);
        } catch {
          setConnOk(false);
        }
      };
      void poll();
      pollId = window.setInterval(poll, 15000);
    };
    const stopPolling = () => {
      if (pollId !== null) {
        window.clearInterval(pollId);
        pollId = null;
      }
    };
    const start = () => {
      try {
        const es = new EventSource('/api/events');
        esRef.current = es;
        es.addEventListener('snapshot', (ev) => {
          try {
            setLive(JSON.parse((ev as MessageEvent).data) as LiveSnapshot);
            setConnOk(true);
          } catch {
            /* ignore */
          }
        });
        es.onopen = () => {
          setConnOk(true);
          stopPolling();
        };
        es.onerror = () => {
          es.close();
          esRef.current = null;
          if (!stopped) {
            startPolling();
            window.setTimeout(() => {
              if (!stopped && !esRef.current) start();
            }, 20000);
          }
        };
      } catch {
        startPolling();
      }
    };
    start();
    return () => {
      stopped = true;
      esRef.current?.close();
      esRef.current = null;
      stopPolling();
    };
  }, []);

  const toggleDemo = async () => {
    if (!boot) return;
    const starting = !boot.demo;
    if (starting && !window.confirm('进入演示模式：将切换到独立演示库并加载模拟数据（不代表实时行情），正式库不受影响。继续？')) return;
    setSwitching(true);
    try {
      await apiPost(starting ? '/demo/start' : '/demo/stop');
      toast(starting ? '已进入演示模式（模拟数据）' : '已退出演示模式，回到正式库', 'ok');
      window.location.href = '/';
      window.location.reload();
    } catch (e) {
      toast(`切换失败：${e instanceof Error ? e.message : String(e)}`, 'err');
    } finally {
      setSwitching(false);
    }
  };

  const status = live?.freshness?.status ?? 'empty';
  const statusLabel: Record<string, string> = {
    live: '行情有效',
    stale: '数据陈旧',
    offline: '离线/未配置',
    empty: '待导入',
    demo: '演示模式',
  };
  const unread = live?.unread ?? 0;
  const isDemo = boot?.demo === true;

  return (
    <div className="app-shell">
      <header className="topbar">
        <Link to="/" className="brand">
          <img width="30" height="30" src="/logo.svg" alt="" />
          CS2Radar
        </Link>
        <nav className="nav-desktop" aria-label="主导航">
          {NAV.map((n) => (
            <NavLink key={n.to} to={n.to} end={n.end} className={({ isActive }) => `nav-link ${isActive ? 'active' : ''}`}>
              {n.label}
              {n.to === '/notifications' && unread > 0 ? (
                <span className="badge up" style={{ marginLeft: 4, padding: '0 5px' }}>
                  {unread > 99 ? '99+' : unread}
                </span>
              ) : null}
            </NavLink>
          ))}
        </nav>
        <div className="topbar-status">
          <span className="hide-mobile" title={live?.freshness?.quote_latest_at ?? undefined}>
            <span className={`dot ${connOk ? status : 'offline'}`} /> {connOk ? statusLabel[status] ?? status : '连接中断'}
            {live?.as_of ? ` · ${fmtShortTime(live.as_of)}` : ''}
          </span>
          <button
            className={`btn sm ${isDemo ? 'danger' : ''}`}
            onClick={toggleDemo}
            disabled={switching || !boot}
            title={isDemo ? '退出演示并回到正式库' : '切换到独立演示库（模拟数据）'}
          >
            {switching ? '切换中…' : isDemo ? '退出演示' : '演示模式'}
          </button>
        </div>
      </header>

      {isDemo ? (
        <div className="demo-banner" role="status">
          <span>⚠ 演示模式 · 当前显示的是模拟数据，不是实时行情 · 使用独立演示库</span>
          <button className="btn sm danger" onClick={toggleDemo} disabled={switching}>
            退出演示
          </button>
        </div>
      ) : null}

      {!connOk ? (
        <div className="notice err" style={{ margin: '8px 16px 0' }}>
          无法连接本机服务，请确认 CS2Radar 正在运行（scripts\start.bat）。数据可能不是最新。
        </div>
      ) : null}

      {boot?.steamdt?.auth_disabled ? (
        <div className="notice warn" style={{ margin: '8px 16px 0' }}>
          SteamDT 拒绝了凭证，相关外部调用已停用。请在本机核对环境变量 STEAMDT_API_KEY 后重启服务或在
          <Link to="/settings"> 设置页 </Link>
          确认恢复。当前展示最后有效快照/空态。
        </div>
      ) : null}

      <main className="main">
        {boot?.steam_coverage && (!!boot.steam_coverage.missing || !!boot.buff_pending) && !boot.demo && ['/', '/holdings'].includes(location.pathname) &&
          <div className="notice info" role="status" style={{marginBottom:16}}>
            Steam 上次可见 {boot.steam_coverage.visible} / {boot.steam_coverage.reported} 件
            {!!boot.buff_pending && <> · BUFF 补录 {boot.buff_pending} 件，待匹配 Steam ID</>}
            {boot.inventory.total_quantity < boot.steam_coverage.reported && <> · 仍缺 {boot.steam_coverage.reported - boot.inventory.total_quantity} 件</>}
            {'　'}<Link to="/import">核对库存 →</Link>
          </div>}
        <Routes>
          <Route path="/" element={<OverviewPage />} />
          <Route path="/holdings" element={<HoldingsPage />} />
          <Route path="/holdings/:itemId" element={<HoldingDetailPage />} />
          <Route path="/import" element={<ImportPage />} />
          <Route path="/market" element={<MarketPage />} />
          <Route path="/research" element={<ItemLookup />} />
          <Route path="/watchlist" element={<WatchlistPage />} />
          <Route path="/discover" element={<DiscoverPage />} />
          <Route path="/signals" element={<SignalsPage />} />
          <Route path="/notifications" element={<NotificationsPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </main>

      <nav className="tabbar-mobile" aria-label="移动端导航">
        {NAV.filter((n) => ['/', '/holdings', '/market', '/research', '/discover', '/signals', '/notifications', '/settings'].includes(n.to)).map((n) => (
          <NavLink key={n.to} to={n.to} end={n.end} className={({ isActive }) => `nav-link ${isActive ? 'active' : ''}`}>
            <span className="tab-ico" aria-hidden>
              {n.ico}
            </span>
            <span>
              {n.label}
              {n.to === '/notifications' && unread > 0 ? ` (${unread > 99 ? '99+' : unread})` : ''}
            </span>
          </NavLink>
        ))}
      </nav>
    </div>
  );
}

export default function App() {
  return (
    <ToastProvider>
      <Shell />
    </ToastProvider>
  );
}
