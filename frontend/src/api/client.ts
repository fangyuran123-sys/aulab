import type {
  ArenaRequestPayload,
  ArenaRunDetail,
  BacktestRunDetail,
  BacktestRunSummary,
  BacktestSubmitPayload,
  DataSourceMapping,
  DataSourcePreview,
  EaCatalogItem,
  EaPreviewResponse,
  InstrumentSpec,
  JournalAnalysisResponse,
  LeaderboardEntry,
  LiveChartRequestPayload,
  LiveChartResponse,
  MonitorAiReviewResponse,
  MonitorBoardResponse,
  MacroCalendarResponse,
  MultiStartReport,
  OhlcvBar,
  PortfolioAnalysisResponse,
  PortfolioAnalyzePayload,
  PortfolioSimulatePayload,
  SignalAiReviewResponse,
  StrategySummary,
  SweepAiAuditResponse,
  SweepRequestPayload,
  SweepRunDetail,
  SweepRunSummary,
  TelegramConfigUpdatePayload,
  TelegramConfigView,
} from './types';

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = {};
  if (init?.body !== undefined) {
    headers['Content-Type'] = 'application/json';
  }
  const res = await fetch(path, {
    ...init,
    headers: { ...headers, ...(init?.headers as Record<string, string> | undefined) },
  });
  if (!res.ok) {
    const body = await res.text();
    let msg = body || `HTTP ${res.status}`;
    try {
      const parsed = JSON.parse(body) as { detail?: unknown };
      if (typeof parsed.detail === 'string') {
        msg = parsed.detail;
      } else if (Array.isArray(parsed.detail)) {
        msg = parsed.detail
          .map((item: { loc?: unknown[]; msg?: string }) =>
            item.loc ? `${item.loc.join('.')}: ${item.msg ?? ''}` : (item.msg ?? JSON.stringify(item)),
          )
          .join('; ');
      }
    } catch {
      // Raw non-JSON response body
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

export const api = {
  health: (signal?: AbortSignal) =>
    apiFetch<{ status: string; state_backend: string }>('/api/health', { signal }),
  listInstruments: (signal?: AbortSignal) =>
    apiFetch<InstrumentSpec[]>('/api/instruments', { signal }),

  listDatasources: (signal?: AbortSignal) =>
    apiFetch<DataSourceMapping[]>('/api/datasources', { signal }),
  createDatasource: (payload: DataSourceMapping) =>
    apiFetch<DataSourceMapping>('/api/datasources', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  deleteDatasource: (id: string) =>
    apiFetch<{ deleted: string }>(`/api/datasources/${id}`, { method: 'DELETE' }),
  inspectPg: (body: { dsn?: string; schema_name: string; table_name?: string }) =>
    apiFetch<{ tables: string[]; columns: Array<{ name: string; type: string }> }>(
      '/api/datasources/inspect',
      { method: 'POST', body: JSON.stringify(body) },
    ),
  previewDatasource: (id: string) =>
    apiFetch<DataSourcePreview>(`/api/datasources/${id}/preview`, { method: 'POST' }),

  listStrategies: (signal?: AbortSignal) =>
    apiFetch<StrategySummary[]>('/api/strategies', { signal }),
  validateStrategy: (code: string) =>
    apiFetch<{ valid: boolean; error?: string }>('/api/strategies/validate', {
      method: 'POST',
      body: JSON.stringify({ code }),
    }),
  createStrategy: (body: {
    name: string;
    description: string;
    code: string;
    supported_instruments?: string[];
    default_timeframe?: string;
  }) =>
    apiFetch<StrategySummary>('/api/strategies', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  updateStrategy: (
    id: string,
    body: {
      name: string;
      description: string;
      code: string;
      supported_instruments?: string[];
      default_timeframe?: string;
    },
  ) =>
    apiFetch<StrategySummary>(`/api/strategies/${id}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  deleteStrategy: (id: string) =>
    apiFetch<{ deleted: string }>(`/api/strategies/${id}`, { method: 'DELETE' }),

  submitBacktest: (payload: BacktestSubmitPayload) =>
    apiFetch<{ run_id: string; status: string }>('/api/backtests', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  listBacktests: () => apiFetch<BacktestRunSummary[]>('/api/backtests'),
  getBacktest: (id: string) => apiFetch<BacktestRunDetail>(`/api/backtests/${id}`),
  getBacktestBars: (id: string, offset: number, limit: number) =>
    apiFetch<{ total: number; offset: number; bars: OhlcvBar[] }>(
      `/api/backtests/${id}/bars?offset=${offset}&limit=${limit}`,
    ),
  cancelBacktest: (id: string) =>
    apiFetch<{ id: string; status: string }>(`/api/backtests/${id}/cancel`, { method: 'POST' }),
  runBacktestMultiStart: (
    id: string,
    body: { start_count: number; warmup_bars: number; close_on_end: boolean },
  ) =>
    apiFetch<MultiStartReport>(`/api/backtests/${id}/multi-start`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  submitSweep: (payload: SweepRequestPayload) =>
    apiFetch<{ sweep_id: string; status: string; total_trials: number }>('/api/sweeps', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  listSweeps: () => apiFetch<SweepRunSummary[]>('/api/sweeps'),
  getSweep: (id: string) => apiFetch<SweepRunDetail>(`/api/sweeps/${id}`),
  cancelSweep: (id: string) =>
    apiFetch<{ id: string; status: string }>(`/api/sweeps/${id}/cancel`, { method: 'POST' }),

  fetchLiveChart: (payload: LiveChartRequestPayload, signal?: AbortSignal) =>
    apiFetch<LiveChartResponse>('/api/live-chart', {
      method: 'POST',
      body: JSON.stringify(payload),
      signal,
    }),

  getTelegramConfig: (signal?: AbortSignal) =>
    apiFetch<TelegramConfigView>('/api/telegram', { signal }),
  updateTelegramConfig: (payload: TelegramConfigUpdatePayload) =>
    apiFetch<TelegramConfigView>('/api/telegram', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  testTelegramPush: (body: {
    bot_token?: string | null;
    chat_id?: string | null;
    label?: string | null;
    macro_test?: boolean;
  }) =>
    apiFetch<{ ok: boolean }>('/api/telegram/test', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  getLeaderboard: () => apiFetch<LeaderboardEntry[]>('/api/leaderboard'),
  submitArena: (payload: ArenaRequestPayload) =>
    apiFetch<{ arena_id: string; status: string; total_candidates: number }>('/api/leaderboard/arena', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getLatestArena: () => apiFetch<ArenaRunDetail | null>('/api/leaderboard/arena/latest'),
  getArenaDetail: (id: string) => apiFetch<ArenaRunDetail>(`/api/leaderboard/arena/${id}`),

  analyzePortfolio: (payload: PortfolioAnalyzePayload) =>
    apiFetch<PortfolioAnalysisResponse>('/api/portfolio/analyze', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  simulatePortfolio: (payload: PortfolioSimulatePayload) =>
    apiFetch<PortfolioAnalysisResponse>('/api/portfolio/simulate', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  reviewLiveChartAi: (payload: LiveChartRequestPayload) =>
    apiFetch<SignalAiReviewResponse>('/api/live-chart/ai-review', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  auditSweepAi: (sweepId: string, topN = 6) =>
    apiFetch<SweepAiAuditResponse>(`/api/sweeps/${sweepId}/ai-audit`, {
      method: 'POST',
      body: JSON.stringify({ top_n: topN }),
    }),

  getEaCatalog: () => apiFetch<EaCatalogItem[]>('/api/ea/catalog'),
  previewEa: (filename: string, mode: 'hedging' | 'netting') =>
    apiFetch<EaPreviewResponse>(
      `/api/ea/preview/${encodeURIComponent(filename)}?mode=${mode}`,
    ),

  getMonitorBoard: (
    opts?: {
      datasource_id?: string;
      contract?: string;
      min_tier?: 'S' | 'A' | 'B';
      max_items?: number;
      include_ids?: string[];
      force_refresh?: boolean;
    },
    signal?: AbortSignal,
  ) => {
    const qs = new URLSearchParams();
    if (opts?.datasource_id) qs.set('datasource_id', opts.datasource_id);
    if (opts?.contract) qs.set('contract', opts.contract);
    if (opts?.min_tier) qs.set('min_tier', opts.min_tier);
    if (opts?.max_items) qs.set('max_items', String(opts.max_items));
    if (opts?.include_ids && opts.include_ids.length > 0) {
      qs.set('include_ids', opts.include_ids.join(','));
    }
    if (opts?.force_refresh) qs.set('force_refresh', 'true');
    const q = qs.toString();
    return apiFetch<MonitorBoardResponse>(`/api/live/monitor-board${q ? `?${q}` : ''}`, { signal });
  },
  reviewMonitorBoardAi: (opts?: {
    datasource_id?: string;
    contract?: string;
    min_tier?: 'S' | 'A' | 'B';
    max_items?: number;
    include_ids?: string[];
  }) => {
    const qs = new URLSearchParams();
    if (opts?.datasource_id) qs.set('datasource_id', opts.datasource_id);
    if (opts?.contract) qs.set('contract', opts.contract);
    if (opts?.min_tier) qs.set('min_tier', opts.min_tier);
    if (opts?.max_items) qs.set('max_items', String(opts.max_items));
    if (opts?.include_ids && opts.include_ids.length > 0) {
      qs.set('include_ids', opts.include_ids.join(','));
    }
    const q = qs.toString();
    return apiFetch<MonitorAiReviewResponse>(
      `/api/live/monitor-board/ai-review${q ? `?${q}` : ''}`,
      { method: 'POST' },
    );
  },

  getMacroCalendar: (opts?: { days_past?: number; days_ahead?: number; instrument?: string }) => {
    const qs = new URLSearchParams();
    if (opts?.instrument) qs.set('instrument', opts.instrument);
    if (opts?.days_past != null) qs.set('days_past', String(opts.days_past));
    if (opts?.days_ahead != null) qs.set('days_ahead', String(opts.days_ahead));
    const q = qs.toString();
    return apiFetch<MacroCalendarResponse>(`/api/macro-calendar${q ? `?${q}` : ''}`);
  },
  syncMacroCalendar: (opts?: { days_past?: number; days_ahead?: number; instrument?: string }) => {
    const qs = new URLSearchParams();
    if (opts?.instrument) qs.set('instrument', opts.instrument);
    if (opts?.days_past != null) qs.set('days_past', String(opts.days_past));
    if (opts?.days_ahead != null) qs.set('days_ahead', String(opts.days_ahead));
    const q = qs.toString();
    return apiFetch<MacroCalendarResponse>(`/api/macro-calendar/sync${q ? `?${q}` : ''}`, {
      method: 'POST',
    });
  },

  analyzeTradeJournal: (body: {
    filename: string;
    content_base64: string;
    broker_utc_offset_hours: number;
  }) =>
    apiFetch<JournalAnalysisResponse>('/api/journal/analyze', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  getSampleTradeJournal: () => apiFetch<JournalAnalysisResponse>('/api/journal/sample'),
};
