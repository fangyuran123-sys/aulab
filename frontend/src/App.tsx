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
const WorkbenchView = lazy(() =>
  import('./views/WorkbenchView').then((m) => ({ default: m.WorkbenchView })),
);

type ActiveView = 'monitor' | 'macro' | 'live' | 'telegram' | 'ea' | 'strategies' | 'leaderboard' | 'portfolio' | 'workbench' | 'sweep' | 'report' | 'history';

const VALID_VIEWS = new Set<ActiveView>([
  'monitor',
  'macro',
  'live',
  'telegram',
  'ea',
  'strategies',
  'leaderboard',
  'portfolio',
  'workbench',
  'sweep',
  'report',
  'history',
]);
const STORAGE_VIEW_KEY = 'aulab:active_view';
const STORAGE_RUN_KEY = 'aulab:selected_run_id';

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
  const [backendState, setBackendState] = useState<string>('connecting...');
  const [tgActive, setTgActive] = useState<boolean>(false);
  const [isDark, setIsDark] = useState<boolean>(
    () => window.matchMedia('(prefers-color-scheme: dark)').matches,
  );

  const prevViewRef = useRef<ActiveView>(view);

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
    const onChange = (e: MediaQueryListEvent) => setIsDark(e.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  async function loadStrategies() {
    setStrategies(await api.listStrategies());
  }

  async function loadDatasources() {
    setDatasources(await api.listDatasources());
  }

  useEffect(() => {
    void (async () => {
      try {
        const [h, inst, ds, strats, tg] = await Promise.all([
          api.health(),
          api.listInstruments(),
          api.listDatasources(),
          api.listStrategies(),
          api.getTelegramConfig().catch(() => null),
        ]);
        setBackendState(h.state_backend);
        setInstruments(inst);
        setDatasources(ds);
        setStrategies(strats);
        if (tg) setTgActive(tg.enabled);
      } catch (err) {
        setBackendState(`error: ${String(err)}`);
      }
    })();
  }, []);

  useEffect(() => {
    // Only re-check Telegram status when returning from the Telegram settings tab.
    const prev = prevViewRef.current;
    prevViewRef.current = view;
    if (prev === 'telegram' && view !== 'telegram') {
      void api
        .getTelegramConfig()
        .then((tg) => setTgActive(tg.enabled))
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

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">Au</span>
          <div>
            <div className="brand-title">AuLab</div>
            <div className="brand-sub">黄金量化工作台</div>
          </div>
        </div>

        <nav className="nav-links" aria-label="主导航">
          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'monitor' ? 'page' : undefined}
            onClick={() => setView('monitor')}
          >
            监控首页
          </button>
          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'macro' ? 'page' : undefined}
            onClick={() => setView('macro')}
          >
            宏观日历
          </button>
          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'live' ? 'page' : undefined}
            onClick={() => setView('live')}
          >
            实时看盘
          </button>
          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'telegram' ? 'page' : undefined}
            onClick={() => setView('telegram')}
          >
            {tgActive && <span className="status-dot" title="后台推送运行中" />}
            TG 信号推送
          </button>
          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'ea' ? 'page' : undefined}
            onClick={() => setView('ea')}
          >
            EA 下载中心
          </button>

          <span className="nav-divider" aria-hidden="true" />

          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'leaderboard' ? 'page' : undefined}
            onClick={() => setView('leaderboard')}
          >
            策略排行榜
          </button>
          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'portfolio' ? 'page' : undefined}
            onClick={() => setView('portfolio')}
          >
            组合分析
          </button>
          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'strategies' ? 'page' : undefined}
            onClick={() => setView('strategies')}
          >
            策略介绍
          </button>
          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'workbench' ? 'page' : undefined}
            onClick={() => setView('workbench')}
          >
            策略工作台
          </button>
          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'sweep' ? 'page' : undefined}
            onClick={() => setView('sweep')}
          >
            参数寻优
          </button>
          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'report' ? 'page' : undefined}
            onClick={() => setView('report')}
          >
            回测报告
          </button>
          <button
            type="button"
            className="nav-btn"
            aria-current={view === 'history' ? 'page' : undefined}
            onClick={() => setView('history')}
          >
            历史与数据源
          </button>
        </nav>

        <div className="topbar-meta">
          <span className="badge" style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
            <span
              className="status-dot"
              style={{
                background: backendState.startsWith('error') ? 'var(--neg)' : 'var(--pos)',
              }}
            />
            {backendState}
          </span>
        </div>
      </header>

      <main className="main-area">
        <Suspense fallback={<div className="card">正在加载视图…</div>}>
          {view === 'monitor' && (
            <MonitorHomeView
              datasources={datasources}
              strategies={strategies}
              onApplyToLive={handleApplyToLive}
              onOpenLeaderboard={() => setView('leaderboard')}
              onOpenMacroCalendar={() => setView('macro')}
            />
          )}
          {view === 'macro' && <MacroCalendarView />}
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
