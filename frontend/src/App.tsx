import { useEffect, useState } from 'react';
import { api } from './api/client';
import type { BacktestRunDetail, DataSourceMapping, InstrumentSpec, StrategySummary } from './api/types';
import { HistoryDataSourcesView } from './views/HistoryDataSourcesView';
import { ReportView } from './views/ReportView';
import { WorkbenchView } from './views/WorkbenchView';

type ActiveView = 'workbench' | 'report' | 'history';

export function App() {
  const [view, setView] = useState<ActiveView>('workbench');
  const [instruments, setInstruments] = useState<InstrumentSpec[]>([]);
  const [datasources, setDatasources] = useState<DataSourceMapping[]>([]);
  const [strategies, setStrategies] = useState<StrategySummary[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [reloadDetail, setReloadDetail] = useState<BacktestRunDetail | null>(null);
  const [backendState, setBackendState] = useState<string>('connecting...');
  const [isDark, setIsDark] = useState<boolean>(
    () => window.matchMedia('(prefers-color-scheme: dark)').matches,
  );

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
        const [h, inst, ds, strats] = await Promise.all([
          api.health(),
          api.listInstruments(),
          api.listDatasources(),
          api.listStrategies(),
        ]);
        setBackendState(h.state_backend);
        setInstruments(inst);
        setDatasources(ds);
        setStrategies(strats);
      } catch (err) {
        setBackendState(`error: ${String(err)}`);
      }
    })();
  }, []);

  function openReport(runId: string) {
    setSelectedRunId(runId);
    setView('report');
  }

  async function handleReloadToWorkbench(runId: string) {
    const detail = await api.getBacktest(runId);
    setReloadDetail(detail);
    setView('workbench');
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span>AuLab</span>
          <small>黄金策略回测平台 (AU · GC · XAU) · 存储: {backendState}</small>
        </div>
        <nav className="nav-links" aria-label="主导航">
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
      </header>

      <main className="main-area">
        {view === 'workbench' && (
          <WorkbenchView
            instruments={instruments}
            datasources={datasources}
            strategies={strategies}
            isDark={isDark}
            reloadDetail={reloadDetail}
            onReloadConsumed={() => setReloadDetail(null)}
            onStrategiesChanged={loadStrategies}
            onOpenReport={openReport}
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
      </main>
    </div>
  );
}
