import { Suspense, lazy, useEffect, useRef, useState } from 'react';
import { api } from './api/client';
import type { DataSourceMapping, InstrumentSpec, LiveChartPreset, StrategySummary } from './api/types';
import type { WorkbenchPreset } from './views/SweepView';

const EaCenterView = lazy(() =>
  import('./views/EaCenterView').then((m) => ({ default: m.EaCenterView })),
);
const HistoryDataSourcesView = lazy(() =>
  import('./views/HistoryDataSourcesView').then((m) => ({ default: m.HistoryDataSourcesView })),
);
const LeaderboardView = lazy(() =>
  import('./views/LeaderboardView').then((m) => ({ default: m.LeaderboardView })),
);
const LiveChartView = lazy(() =>
  import('./views/LiveChartView').then((m) => ({ default: m.LiveChartView })),
);
const MacroCalendarView = lazy(() =>
  import('./views/MacroCalendarView').then((m) => ({ default: m.MacroCalendarView })),
);
const MonitorHomeView = lazy(() =>
  import('./views/MonitorHomeView').then((m) => ({ default: m.MonitorHomeView })),
);
const PortfolioView = lazy(() =>
  import('./views/PortfolioView').then((m) => ({ default: m.PortfolioView })),
);
const ReportView = lazy(() =>
  import('./views/ReportView').then((m) => ({ default: m.ReportView })),
);
const StrategiesGuideView = lazy(() =>
  import('./views/StrategiesGuideView').then((m) => ({ default: m.StrategiesGuideView })),
);
const SweepView = lazy(() =>
  import('./views/SweepView').then((m) => ({ default: m.SweepView })),
);
const TelegramAlertsView = lazy(() =>
  import('./views/TelegramAlertsView').then((m) => ({ default: m.TelegramAlertsView })),
);
const TradeJournalView = lazy(() =>
  import('./views/TradeJournalView').then((m) => ({ default: m.TradeJournalView })),
);
const WorkbenchView = lazy(() =>
  import('./views/WorkbenchView').then((m) => ({ default: m.WorkbenchView })),
);

type ActiveView =
  | 'monitor'
  | 'macro'
  | 'live'
  | 'journal'
  | 'telegram'
  | 'ea'
  | 'strategies'
  | 'leaderboard'
  | 'portfolio'
  | 'workbench'
  | 'sweep'
  | 'report'
  | 'history';

type WorkspaceKey = 'live_ops' | 'alpha_hub' | 'lab';
type ThemeMode = 'auto' | 'dark' | 'light';

interface NavTabItem {
  id: ActiveView;
  label: string;
  dot?: boolean;
}

const WORKSPACES: Array<{
  key: WorkspaceKey;
  label: string;
  desc: string;
  tabs: NavTabItem[];
}> = [
  {
    key: 'live_ops',
    label: '实盘作战',
    desc: '盯盘 · 日历 · 复盘 · EA',
    tabs: [
      { id: 'monitor', label: '监控首页' },
      { id: 'macro', label: '宏观日历' },
      { id: 'live', label: '实时看盘' },
      { id: 'journal', label: '实盘复盘' },
      { id: 'telegram', label: 'TG 推送', dot: true },
      { id: 'ea', label: 'EA 下载' },
    ],
  },
  {
    key: 'alpha_hub',
    label: '投研组合',
    desc: '排行 · 风险平价 · 图鉴',
    tabs: [
      { id: 'leaderboard', label: '策略排行榜' },
      { id: 'portfolio', label: '组合分析' },
      { id: 'strategies', label: '策略图鉴' },
    ],
  },
  {
    key: 'lab',
    label: '策略工坊',
    desc: '回测 · 寻优 · 数据源',
    tabs: [
      { id: 'workbench', label: '策略工作台' },
      { id: 'sweep', label: '参数寻优' },
      { id: 'report', label: '回测报告' },
      { id: 'history', label: '历史与数据源' },
    ],
  },
];

const VIEW_TO_WORKSPACE = new Map<ActiveView, WorkspaceKey>(
  WORKSPACES.flatMap((ws) => ws.tabs.map((t) => [t.id, ws.key] as const)),
);

const VALID_VIEWS = new Set<ActiveView>(
  WORKSPACES.flatMap((ws) => ws.tabs.map((t) => t.id)),
);
const STORAGE_VIEW_KEY = 'aulab:active_view';
const STORAGE_RUN_KEY = 'aulab:selected_run_id';
const STORAGE_THEME_KEY = 'aulab:theme_mode';
const STARTUP_TIMEOUT_MS = 10_000;

function loadThemeMode(): ThemeMode {
  try {
    const raw = window.localStorage.getItem(STORAGE_THEME_KEY);
    if (raw === 'dark' || raw === 'light' || raw === 'auto') return raw;
  } catch {
    // Ignore storage access errors.
  }
  return 'auto';
}

function resolveInitialView(): ActiveView {
  const hash = window.location.hash.replace(/^#/, '') as ActiveView;
  if (VALID_VIEWS.has(hash)) return hash;
  try {
    const saved = window.localStorage.getItem(STORAGE_VIEW_KEY) as ActiveView | null;
    if (saved && VALID_VIEWS.has(saved)) return saved;
  } catch {
    // Ignore storage access restrictions.
  }
  return 'monitor';
}

export function App() {
  const [view, setView] = useState<ActiveView>(resolveInitialView);
  const [instruments, setInstruments] = useState<InstrumentSpec[]>([]);
  const [datasources, setDatasources] = useState<DataSourceMapping[]>([]);
  const [strategies, setStrategies] = useState<StrategySummary[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(() => {
    try {
      return window.localStorage.getItem(STORAGE_RUN_KEY);
    } catch {
      return null;
    }
  });
  const [workbenchPreset, setWorkbenchPreset] = useState<WorkbenchPreset | null>(null);
  const [livePreset, setLivePreset] = useState<LiveChartPreset | null>(null);
  const [guideStrategyId, setGuideStrategyId] = useState<string | null>(null);
  const [backendState, setBackendState] = useState<string>('connecting...');
  const [tgActive, setTgActive] = useState<boolean | null>(null);
  const [startupErrors, setStartupErrors] = useState<Record<string, string>>({});
  const [themeMode, setThemeMode] = useState<ThemeMode>(loadThemeMode);
  const [osDark, setOsDark] = useState<boolean>(
    () => window.matchMedia('(prefers-color-scheme: dark)').matches,
  );
  const isDark = themeMode === 'auto' ? osDark : themeMode === 'dark';

  const refreshedResources = useRef(new Set<string>());
  const prevViewRef = useRef<ActiveView>(view);
  const lastViewByWsRef = useRef<Record<WorkspaceKey, ActiveView>>({
    live_ops: 'monitor',
    alpha_hub: 'leaderboard',
    lab: 'workbench',
  });

  useEffect(() => {
    const ws = VIEW_TO_WORKSPACE.get(view);
    if (ws) lastViewByWsRef.current[ws] = view;
  }, [view]);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_THEME_KEY, themeMode);
    } catch {
      // Ignore storage access errors.
    }
    const root = document.documentElement;
    if (themeMode === 'auto') {
      root.removeAttribute('data-theme');
    } else {
      root.setAttribute('data-theme', themeMode);
    }
  }, [themeMode]);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_VIEW_KEY, view);
    } catch {
      // Ignore storage access restrictions.
    }
    if (window.location.hash !== `#${view}`) {
      window.history.pushState(null, '', `#${view}`);
    }
  }, [view]);

  useEffect(() => {
    const onHashChange = () => {
      const next = window.location.hash.replace(/^#/, '') as ActiveView;
      if (VALID_VIEWS.has(next)) setView(next);
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  useEffect(() => {
    try {
      if (selectedRunId) {
        window.localStorage.setItem(STORAGE_RUN_KEY, selectedRunId);
      }
    } catch {
      // Ignore storage access restrictions.
    }
  }, [selectedRunId]);

  useEffect(() => {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const onChange = (e: MediaQueryListEvent) => setOsDark(e.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  async function loadStrategies() {
    setStrategies(await api.listStrategies());
    markResourceRefreshed('策略目录');
  }

  async function loadDatasources() {
    setDatasources(await api.listDatasources());
    markResourceRefreshed('数据源');
  }

  function markResourceRefreshed(resource: string) {
    refreshedResources.current.add(resource);
    setStartupErrors((previous) => {
      if (!Object.hasOwn(previous, resource)) return previous;
      const next = { ...previous };
      delete next[resource];
      return next;
    });
  }

  useEffect(() => {
    const controller = new AbortController();
    const deadline = AbortSignal.timeout(STARTUP_TIMEOUT_MS);
    const signal = AbortSignal.any([controller.signal, deadline]);

    function load<T>(resource: string, request: Promise<T>, onSuccess: (value: T) => void) {
      const isStale = () => controller.signal.aborted || refreshedResources.current.has(resource);
      return request.then(
        (value) => {
          if (!isStale()) onSuccess(value);
        },
        (error: unknown) => {
          if (isStale()) return;
          const message = deadline.aborted ? '请求超时' : '加载失败';
          setStartupErrors((previous) => ({ ...previous, [resource]: message }));
          if (resource === '后端状态') setBackendState(`error: ${String(error)}`);
        },
      );
    }

    void load('后端状态', api.health(signal), (health) => setBackendState(health.state_backend));
    void load('交易标的', api.listInstruments(signal), setInstruments);
    void load('数据源', api.listDatasources(signal), setDatasources);
    void load('策略目录', api.listStrategies(signal), setStrategies);
    void load('Telegram 配置', api.getTelegramConfig(signal), (config) => setTgActive(config.enabled));

    return () => controller.abort();
  }, []);

  useEffect(() => {
    // Only re-check Telegram status when returning from the Telegram settings tab.
    const prev = prevViewRef.current;
    prevViewRef.current = view;
    if (prev === 'telegram' && view !== 'telegram') {
      void api
        .getTelegramConfig()
        .then((tg) => {
          setTgActive(tg.enabled);
          markResourceRefreshed('Telegram 配置');
        })
        .catch(() => null);
    }
  }, [view]);

  function openReport(runId: string) {
    setSelectedRunId(runId);
    setView('report');
  }

  async function handleReloadToWorkbench(runId: string) {
    try {
      const detail = await api.getBacktest(runId);
      setWorkbenchPreset({
        strategy_id: detail.strategy_id,
        instrument: detail.instrument,
        datasource_id: detail.datasource_id,
        contract_mode: detail.contract_mode,
        contract: detail.contract ?? null,
        roll_adjust: detail.roll_adjust,
        timeframe: detail.timeframe as WorkbenchPreset['timeframe'],
        start_date: detail.start_time.slice(0, 10),
        end_date: detail.end_time.slice(0, 10),
        params: detail.params,
        cost: detail.cost,
      });
      setView('workbench');
    } catch (err) {
      setBackendState(`error: ${String(err)}`);
    }
  }

  function handleApplySweepPreset(preset: WorkbenchPreset) {
    setWorkbenchPreset(preset);
    setView('workbench');
  }

  function handleApplyToLive(preset: LiveChartPreset) {
    setLivePreset(preset);
    setView('live');
  }

  const activeWorkspaceKey: WorkspaceKey = VIEW_TO_WORKSPACE.get(view) ?? 'live_ops';
  const activeWorkspace = WORKSPACES.find((w) => w.key === activeWorkspaceKey) ?? WORKSPACES[0];

  function handleSelectWorkspace(wsKey: WorkspaceKey) {
    if (wsKey === activeWorkspaceKey) return;
    const target = lastViewByWsRef.current[wsKey] ?? WORKSPACES.find((w) => w.key === wsKey)?.tabs[0]?.id ?? 'monitor';
    setView(target);
  }

  function cycleThemeMode() {
    setThemeMode((prev) => (prev === 'auto' ? 'dark' : prev === 'dark' ? 'light' : 'auto'));
  }

  return (
    <div className="app-shell">
      <header className="topbar-shell">
        <div className="topbar-primary">
          <button
            type="button"
            className="brand brand-btn"
            onClick={() => setView('monitor')}
            title="回到监控首页"
          >
            <span className="brand-mark">Au</span>
            <div className="brand-copy">
              <div className="brand-title">AuLab</div>
              <div className="brand-sub">黄金量化作战台</div>
            </div>
          </button>

          {/* Primary 3-Workspace Switcher */}
          <nav className="ws-switcher" aria-label="工作区切换">
            {WORKSPACES.map((ws) => {
              const active = ws.key === activeWorkspaceKey;
              return (
                <button
                  key={ws.key}
                  type="button"
                  className={`ws-btn ${active ? 'is-active' : ''}`}
                  aria-pressed={active}
                  onClick={() => handleSelectWorkspace(ws.key)}
                  title={ws.desc}
                >
                  <span className="ws-label">{ws.label}</span>
                  <span className="ws-desc">{ws.desc}</span>
                </button>
              );
            })}
          </nav>

          <div className="topbar-meta">
            <button
              type="button"
              className={`meta-pill ${tgActive ? 'is-live' : ''}`}
              onClick={() => setView('telegram')}
              title={tgActive === null ? 'Telegram 推送状态未知，点击配置' : tgActive ? 'Telegram 后台推送运行中，点击配置' : 'Telegram 推送未开启，点击配置'}
            >
              <span
                className="status-dot"
                style={{ background: tgActive ? 'var(--pos)' : 'var(--muted)' }}
              />
              TG {tgActive === null ? '未知' : tgActive ? '运行中' : '暂停'}
            </button>
            <span className="meta-pill mono" title={`后端状态：${backendState}`}>
              <span
                className="status-dot"
                style={{
                  background: backendState.startsWith('error')
                    ? 'var(--neg)'
                    : backendState === 'connecting...' ? 'var(--muted)' : 'var(--pos)',
                }}
              />
              {backendState.startsWith('error') ? '离线' : backendState === 'connecting...' ? '连接中' : '在线'}
            </span>
            <button
              type="button"
              className="meta-pill theme-btn"
              onClick={cycleThemeMode}
              title={`切换主题（当前：${themeMode === 'auto' ? '跟随系统' : themeMode === 'dark' ? '深色' : '浅色'}）`}
              aria-label="切换浅色或深色主题"
            >
              {themeMode === 'dark' ? '🌙 深色' : themeMode === 'light' ? '☀️ 浅色' : '🌗 自动'}
            </button>
          </div>
        </div>

        {/* Clean Secondary Sub-Nav for Active Workspace (only 3-6 tabs!) */}
        <nav className="subnav-bar" aria-label={`${activeWorkspace.label}子导航`}>
          <div className="subnav-inner">
            {activeWorkspace.tabs.map((tab) => (
              <button
                key={tab.id}
                type="button"
                className="subnav-btn"
                aria-current={view === tab.id ? 'page' : undefined}
                onClick={() => setView(tab.id)}
              >
                {tab.dot && tgActive && <span className="status-dot" title="后台推送运行中" />}
                <span>{tab.label}</span>
              </button>
            ))}
          </div>
        </nav>
      </header>

      <main className="main-area">
        <div role="status">
          {Object.keys(startupErrors).length > 0 && (
            <div className="error-banner startup-error-banner">
              {Object.entries(startupErrors).map(([resource, message]) => `${resource}${message}`).join('、')}。
            </div>
          )}
        </div>
        <Suspense fallback={<div className="card">正在加载视图…</div>}>
          {view === 'monitor' && (
            <MonitorHomeView
              datasources={datasources}
              strategies={strategies}
              onApplyToLive={handleApplyToLive}
              onOpenLeaderboard={() => setView('leaderboard')}
              onOpenMacroCalendar={() => setView('macro')}
              onOpenStrategyGuide={(sid) => {
                setGuideStrategyId(sid);
                setView('strategies');
              }}
            />
          )}
          {view === 'macro' && <MacroCalendarView />}
          {view === 'journal' && <TradeJournalView isDark={isDark} />}
          {view === 'live' && (
            <LiveChartView
              datasources={datasources}
              strategies={strategies}
              isDark={isDark}
              preset={livePreset}
              onPresetConsumed={() => setLivePreset(null)}
              onOpenTelegram={() => setView('telegram')}
            />
          )}
          {view === 'telegram' && (
            <TelegramAlertsView datasources={datasources} strategies={strategies} />
          )}
          {view === 'ea' && <EaCenterView />}
          {view === 'strategies' && (
            <StrategiesGuideView
              instruments={instruments}
              datasources={datasources}
              strategies={strategies}
              initialStrategyId={guideStrategyId}
              onClearInitialStrategy={() => setGuideStrategyId(null)}
              onApplyToWorkbench={handleApplySweepPreset}
              onApplyToLive={handleApplyToLive}
            />
          )}
          {view === 'leaderboard' && (
            <LeaderboardView
              instruments={instruments}
              datasources={datasources}
              onApplyToWorkbench={handleApplySweepPreset}
              onApplyToLive={handleApplyToLive}
              onOpenReport={openReport}
            />
          )}
          {view === 'portfolio' && (
            <PortfolioView
              instruments={instruments}
              datasources={datasources}
              strategies={strategies}
              isDark={isDark}
            />
          )}
          {view === 'workbench' && (
            <WorkbenchView
              instruments={instruments}
              datasources={datasources}
              strategies={strategies}
              isDark={isDark}
              preset={workbenchPreset}
              onPresetConsumed={() => setWorkbenchPreset(null)}
              onStrategiesChanged={loadStrategies}
              onOpenReport={openReport}
            />
          )}
          {view === 'sweep' && (
            <SweepView
              instruments={instruments}
              datasources={datasources}
              strategies={strategies}
              isDark={isDark}
              onApplyToWorkbench={handleApplySweepPreset}
            />
          )}
          {view === 'report' && <ReportView runId={selectedRunId} isDark={isDark} />}
          {view === 'history' && (
            <HistoryDataSourcesView
              datasources={datasources}
              onDatasourcesChanged={loadDatasources}
              onOpenReport={openReport}
              onReloadToWorkbench={(runId) => void handleReloadToWorkbench(runId)}
            />
          )}
        </Suspense>
      </main>
    </div>
  );
}
