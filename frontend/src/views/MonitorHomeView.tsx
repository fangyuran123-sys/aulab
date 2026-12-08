import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../api/client';
import type {
  DataSourceMapping,
  LiveChartPreset,
  MonitorAiReviewResponse,
  MonitorBoardResponse,
  MonitorScoutItem,
  MonitorTileItem,
  MonitorTransitionEvent,
  StrategySummary,
} from '../api/types';

interface Props {
  datasources: DataSourceMapping[];
  strategies: StrategySummary[];
  onApplyToLive: (preset: LiveChartPreset) => void;
  onOpenLeaderboard?: () => void;
  onOpenMacroCalendar?: () => void;
  onOpenStrategyGuide?: (strategyId: string) => void;
}

const STORAGE_PINNED_KEY = 'aulab:monitor_pinned_ids';
const STORAGE_EQUITY_KEY = 'aulab:monitor_manual_equity';
const STORAGE_RISK_PCT_KEY = 'aulab:monitor_manual_risk_pct';
const TEAM_A_IDS = [
  'builtin_first2h_ib_clv_st',
  'builtin_mtf_8h_contango_qstick_st',
  'builtin_contango_tr_drift_chand',
];
const TEAM_B_S4_IDS = [
  'builtin_smc_sweep',
  'builtin_soldiers_elder_power',
  'builtin_monthly_open_week_ib',
];
const LIVE_6_IDS = [...TEAM_A_IDS, ...TEAM_B_S4_IDS];
const TEAM_A_SET = new Set(TEAM_A_IDS);
const TEAM_B_S4_SET = new Set(TEAM_B_S4_IDS);
const LIVE_6_SET = new Set(LIVE_6_IDS);
const CORE5_IDS = [
  'builtin_first2h_ib_clv_st',
  'builtin_london_ny_momentum',
  'builtin_soldiers_elder_power',
  'builtin_chande_qstick_trend',
  'builtin_range_filter_pullback',
];
const CORE5_SET = new Set(CORE5_IDS);
const DEFAULT_PINNED_IDS = ['builtin_kobe_7in1'];

function loadNumberStorage(key: string, fallback: number): number {
  try {
    const raw = window.localStorage.getItem(key);
    if (raw) {
      const val = Number(raw);
      if (Number.isFinite(val) && val > 0) return val;
    }
  } catch {
    // Ignore storage access errors.
  }
  return fallback;
}

function formatMacroCountdownZh(minutes: number): string {
  if (minutes <= 0) return '数据冲击中';
  if (minutes < 60) return `${minutes} 分钟后`;
  const days = Math.floor(minutes / 1440);
  const rem = minutes % 1440;
  const hours = Math.floor(rem / 60);
  const mins = rem % 60;
  if (days > 0) return hours > 0 ? `${days}天${hours}小时后` : `${days}天后`;
  return mins > 0 ? `${hours}小时${mins}分后` : `${hours}小时后`;
}

function loadPinnedIds(): string[] {
  try {
    const raw = window.localStorage.getItem(STORAGE_PINNED_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        return parsed.filter((x): x is string => typeof x === 'string' && x.length > 0);
      }
    }
  } catch {
    // Ignore storage access errors.
  }
  return DEFAULT_PINNED_IDS;
}

type TileFilter =
  | 'LIVE6'
  | 'TEAM_A'
  | 'TEAM_B'
  | 'CORE5'
  | 'ACTIONABLE'
  | 'ALL'
  | 'LONG'
  | 'SHORT'
  | 'FLAT'
  | 'S_ONLY';

function formatBeijingShort(iso?: string | null): string {
  if (!iso) return '--';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(5, 16).replace('T', ' ');
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
    .format(d)
    .replace(/\//g, '-');
}

function formatCountdown(msRemaining: number): string {
  if (msRemaining <= 0) return '00:00';
  const totalSec = Math.floor(msRemaining / 1000);
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  const pad = (n: number) => String(n).padStart(2, '0');
  return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function normalizeLiveTimeframe(tf: string): LiveChartPreset['timeframe'] {
  if (tf === '1m' || tf === '5m' || tf === '15m' || tf === '30m' || tf === '1h') return tf;
  return '1h';
}

function actionLabelZh(action: 'BUY' | 'SELL' | 'CLOSE' | null | undefined): string {
  if (action === 'BUY') return '开多';
  if (action === 'SELL') return '开空';
  if (action === 'CLOSE') return '平仓';
  return '暂无';
}

function shortDatasourceLabel(ds: DataSourceMapping): string {
  if (ds.id === 'xau-market-1m') return 'XAU 1m 实盘';
  if (ds.id === 'xau-market-1h') return 'XAU 1h 实盘';
  if (ds.id === 'xau-dukascopy-bid-1h') return 'Dukascopy 1h';
  return `${ds.instrument} ${ds.source_timeframe}`;
}

export function MonitorHomeView({
  datasources,
  strategies,
  onApplyToLive,
  onOpenLeaderboard,
  onOpenMacroCalendar,
  onOpenStrategyGuide,
}: Props) {
  const xauSources = useMemo(
    () => datasources.filter((d) => d.instrument === 'XAU'),
    [datasources],
  );
  const defaultDsId = useMemo(
    () => (xauSources.find((d) => d.source_timeframe === '1m') ?? xauSources[0] ?? datasources[0])?.id ?? '',
    [xauSources, datasources],
  );

  const [datasourceId, setDatasourceId] = useState<string>('');
  const [minTier, setMinTier] = useState<'S' | 'A' | 'B'>('A');
  const [pinnedIds, setPinnedIds] = useState<string[]>(loadPinnedIds);
  const [pollSec, setPollSec] = useState<number>(30);
  const [filter, setFilter] = useState<TileFilter>('LIVE6');
  const [hideSiblings, setHideSiblings] = useState<boolean>(false);
  const [manualEquity, setManualEquity] = useState<number>(() =>
    loadNumberStorage(STORAGE_EQUITY_KEY, 50000),
  );
  const [manualRiskPct, setManualRiskPct] = useState<number>(() =>
    loadNumberStorage(STORAGE_RISK_PCT_KEY, 0.5),
  );
  const [calcStrategyId, setCalcStrategyId] = useState<string>('');

  const [board, setBoard] = useState<MonitorBoardResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [error, setError] = useState<string>('');
  const [countdownText, setCountdownText] = useState<string>('--:--');

  const [aiReview, setAiReview] = useState<MonitorAiReviewResponse | null>(null);
  const [aiLoading, setAiLoading] = useState<boolean>(false);
  const [aiError, setAiError] = useState<string>('');

  const clockOffsetRef = useRef<number>(0);
  const hasBoardRef = useRef<boolean>(false);
  const fetchAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!datasourceId && defaultDsId) {
      setDatasourceId(defaultDsId);
    }
  }, [datasourceId, defaultDsId]);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_PINNED_KEY, JSON.stringify(pinnedIds));
    } catch {
      // Ignore storage access errors.
    }
  }, [pinnedIds]);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_EQUITY_KEY, String(manualEquity));
      window.localStorage.setItem(STORAGE_RISK_PCT_KEY, String(manualRiskPct));
    } catch {
      // Ignore storage access errors.
    }
  }, [manualEquity, manualRiskPct]);

  const effectiveIncludeIds = useMemo(
    () => Array.from(new Set([...LIVE_6_IDS, ...CORE5_IDS, ...pinnedIds])),
    [pinnedIds],
  );
  const pinnedKey = effectiveIncludeIds.join(',');

  const fetchBoard = useCallback(
    async (opts?: { force?: boolean; silent?: boolean }) => {
      fetchAbortRef.current?.abort();
      const ctrl = new AbortController();
      fetchAbortRef.current = ctrl;

      if (!opts?.silent) {
        if (!hasBoardRef.current) setLoading(true);
        else setRefreshing(true);
      }
      setError('');
      try {
        const res = await api.getMonitorBoard(
          {
            datasource_id: datasourceId || undefined,
            min_tier: minTier,
            include_ids: effectiveIncludeIds,
            force_refresh: opts?.force,
          },
          ctrl.signal,
        );
        if (ctrl.signal.aborted) return;
        hasBoardRef.current = true;
        setBoard(res);
        const srvMs = Date.parse(res.server_time);
        if (!Number.isNaN(srvMs)) {
          clockOffsetRef.current = srvMs - Date.now();
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(String(err));
      } finally {
        if (!ctrl.signal.aborted) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [datasourceId, minTier, pinnedKey],
  );

  // Initial load & datasource/tier/pin switch (avoid double-fetch before defaultDsId settles)
  useEffect(() => {
    if (!datasourceId && defaultDsId) return;
    void fetchBoard({ silent: false });
    return () => {
      fetchAbortRef.current?.abort();
    };
  }, [datasourceId, defaultDsId, fetchBoard]);

  // Auto-polling timer
  useEffect(() => {
    if (pollSec <= 0) return undefined;
    if (!datasourceId && defaultDsId) return undefined;
    const id = window.setInterval(() => {
      void fetchBoard({ silent: true });
    }, pollSec * 1000);
    return () => window.clearInterval(id);
  }, [pollSec, datasourceId, defaultDsId, fetchBoard]);

  // Live 1s countdown to next bar close
  useEffect(() => {
    if (!board?.bar_close_time) return undefined;
    const closeMs = Date.parse(board.bar_close_time);
    if (Number.isNaN(closeMs)) return undefined;
    const tick = () => {
      const estNow = Date.now() + clockOffsetRef.current;
      setCountdownText(formatCountdown(closeMs - estNow));
    };
    tick();
    const id = window.setInterval(tick, 1000);
    return () => window.clearInterval(id);
  }, [board?.bar_close_time]);

  async function handleRunAiReview() {
    setAiLoading(true);
    setAiError('');
    try {
      const res = await api.reviewMonitorBoardAi({
        datasource_id: board?.datasource_id || datasourceId || undefined,
        contract: board?.contract,
        min_tier: minTier,
        include_ids: pinnedIds,
      });
      setAiReview(res);
    } catch (err) {
      setAiError(String(err));
    } finally {
      setAiLoading(false);
    }
  }

  function jumpToLiveFromTile(tile: MonitorTileItem) {
    onApplyToLive({
      strategy_id: tile.strategy_id,
      timeframe: normalizeLiveTimeframe(tile.timeframe),
      params: tile.params,
      datasource_id: board?.datasource_id || datasourceId || undefined,
    });
  }

  function jumpToLiveFromEvent(ev: MonitorTransitionEvent) {
    onApplyToLive({
      strategy_id: ev.strategy_id,
      timeframe: normalizeLiveTimeframe(ev.timeframe),
      params: ev.params,
      datasource_id: board?.datasource_id || datasourceId || undefined,
    });
  }

  function jumpToLiveFromScout(sc: MonitorScoutItem) {
    onApplyToLive({
      strategy_id: sc.strategy_id,
      timeframe: sc.timeframe,
      params: sc.params,
      datasource_id: board?.datasource_id || datasourceId || undefined,
    });
  }

  const strategyNameMap = useMemo(() => {
    const m = new Map<string, string>();
    for (const s of strategies) m.set(s.id, s.name);
    for (const t of board?.tiles ?? []) m.set(t.strategy_id, t.strategy_name);
    return m;
  }, [strategies, board?.tiles]);

  const pinCandidates = useMemo(() => {
    const shown = new Set((board?.tiles ?? []).map((t) => t.strategy_id));
    return strategies.filter((s) => !shown.has(s.id) && !pinnedIds.includes(s.id));
  }, [strategies, board?.tiles, pinnedIds]);

  function addPinned(sid: string) {
    if (!sid || pinnedIds.includes(sid)) return;
    setPinnedIds((prev) => [...prev, sid]);
  }

  function removePinned(sid: string) {
    setPinnedIds((prev) => prev.filter((id) => id !== sid));
  }

  const visibleTiles = useMemo(() => {
    const rawTiles = board?.tiles ?? [];
    if (filter === 'LIVE6') {
      const orderMap = new Map(LIVE_6_IDS.map((id, i) => [id, i]));
      return rawTiles
        .filter((t) => LIVE_6_SET.has(t.strategy_id))
        .sort((a, b) => (orderMap.get(a.strategy_id) ?? 99) - (orderMap.get(b.strategy_id) ?? 99));
    }
    if (filter === 'TEAM_A') {
      const orderMap = new Map(TEAM_A_IDS.map((id, i) => [id, i]));
      return rawTiles
        .filter((t) => TEAM_A_SET.has(t.strategy_id))
        .sort((a, b) => (orderMap.get(a.strategy_id) ?? 99) - (orderMap.get(b.strategy_id) ?? 99));
    }
    if (filter === 'TEAM_B') {
      const orderMap = new Map(TEAM_B_S4_IDS.map((id, i) => [id, i]));
      return rawTiles
        .filter((t) => TEAM_B_S4_SET.has(t.strategy_id))
        .sort((a, b) => (orderMap.get(a.strategy_id) ?? 99) - (orderMap.get(b.strategy_id) ?? 99));
    }
    if (filter === 'CORE5') {
      const orderMap = new Map(CORE5_IDS.map((id, i) => [id, i]));
      return rawTiles
        .filter((t) => t.is_core5 || CORE5_SET.has(t.strategy_id))
        .sort(
          (a, b) =>
            (orderMap.get(a.strategy_id) ?? 99) - (orderMap.get(b.strategy_id) ?? 99),
        );
    }
    const tiles = hideSiblings ? rawTiles.filter((t) => t.family_role !== 'SIBLING') : rawTiles;
    if (filter === 'ACTIONABLE') {
      return tiles.filter(
        (t) => t.chase_status === 'FRESH_ENTRY' || t.chase_status === 'PULLBACK_OK',
      );
    }
    if (filter === 'ALL') return tiles;
    if (filter === 'S_ONLY') return tiles.filter((t) => t.tier === 'S');
    return tiles.filter((t) => t.position_state === filter);
  }, [board?.tiles, filter, hideSiblings]);

  const calcTile = useMemo(() => {
    const tiles = board?.tiles ?? [];
    if (calcStrategyId) {
      const found = tiles.find((t) => t.strategy_id === calcStrategyId);
      if (found) return found;
    }
    return (
      tiles.find((t) => t.chase_status === 'FRESH_ENTRY' || t.chase_status === 'PULLBACK_OK') ??
      tiles.find((t) => (t.is_core5 || CORE5_SET.has(t.strategy_id)) && t.position_state !== 'FLAT') ??
      tiles.find((t) => t.is_core5 || CORE5_SET.has(t.strategy_id)) ??
      tiles[0] ??
      null
    );
  }, [board?.tiles, calcStrategyId]);

  const summary = board?.summary;
  const macroLevel = summary?.macro_guard_level ?? 'GREEN';
  const effectiveRiskPct =
    macroLevel === 'RED' ? 0 : macroLevel === 'YELLOW' ? manualRiskPct * 0.5 : manualRiskPct;
  const calcSlDistUsd = useMemo(() => {
    if (calcTile?.sl_distance_pts != null && calcTile.sl_distance_pts > 0.5) {
      return calcTile.sl_distance_pts;
    }
    return Math.max(1.0, (board?.atr_value ?? 15) * 2.5);
  }, [calcTile, board?.atr_value]);
  const calcRiskBudgetUsd = (manualEquity * effectiveRiskPct) / 100;
  // Standard MT5 XAU lot = 100 oz -> $1 move = $100 per 1.00 lot
  const calcMaxLots =
    calcSlDistUsd > 0 && calcRiskBudgetUsd > 0
      ? Math.max(0.01, Math.floor((calcRiskBudgetUsd / (calcSlDistUsd * 100)) * 100) / 100)
      : 0;

  const live6Count = useMemo(
    () => (board?.tiles ?? []).filter((t) => LIVE_6_SET.has(t.strategy_id)).length,
    [board?.tiles],
  );
  const teamACount = useMemo(
    () => (board?.tiles ?? []).filter((t) => TEAM_A_SET.has(t.strategy_id)).length,
    [board?.tiles],
  );
  const teamBCount = useMemo(
    () => (board?.tiles ?? []).filter((t) => TEAM_B_S4_SET.has(t.strategy_id)).length,
    [board?.tiles],
  );
  const core5Count = useMemo(
    () => (board?.tiles ?? []).filter((t) => t.is_core5 || CORE5_SET.has(t.strategy_id)).length,
    [board?.tiles],
  );
  const consensusPct = summary ? Math.min(100, Math.max(0, (summary.weighted_consensus + 100) / 2)) : 50;
  const consensusClass =
    summary?.regime_code === 'STRONG_BULL' || summary?.regime_code === 'BULL_BIAS'
      ? 'is-bull'
      : summary?.regime_code === 'STRONG_BEAR' || summary?.regime_code === 'BEAR_BIAS'
        ? 'is-bear'
        : 'is-neutral';

  return (
    <div className="monitor-page">
      {/* Unified Two-Row Pro Command Card */}
      <section className="card monitor-hero-card">
        <div className="monitor-hero-bar">
          <div className="monitor-hero-left">
            <div className="monitor-quote-block">
              <span className="monitor-live-dot" aria-hidden="true" />
              <span className="monitor-symbol-tag">
                {(board?.contract ?? 'XAUUSD.OTC').replace('.OTC', '')}
              </span>
              <strong className="monitor-price mono">
                {board ? board.last_price.toFixed(2) : '--.--'}
              </strong>
              {board?.change_24h_pct != null && (
                <span className={`monitor-delta mono ${board.change_24h_pct >= 0 ? 'pos' : 'neg'}`}>
                  {board.change_24h_pct >= 0 ? '+' : ''}
                  {board.change_24h_pct.toFixed(2)}%
                </span>
              )}
            </div>

            <div className="monitor-kpi-strip">
              <div className="monitor-kpi">
                <span className="kpi-lbl">ATR(14)</span>
                <strong className="kpi-val mono">{board ? board.atr_value.toFixed(2) : '--'}</strong>
              </div>
              <div className="monitor-kpi">
                <span className="kpi-lbl">收盘倒计时</span>
                <strong className="kpi-val mono">{countdownText}</strong>
              </div>
              <div className="monitor-kpi">
                <span className="kpi-lbl">更新</span>
                <strong className="kpi-val mono" title={board?.cached ? '已收盘K线命中缓存，现价与浮盈实时刷新' : '全量重算完成'}>
                  {formatBeijingShort(board?.server_time).slice(6)}
                </strong>
              </div>
            </div>
          </div>

          <div className="monitor-hero-right">
            <div className="monitor-seg" role="group" aria-label="监控策略级别范围">
              {(
                [
                  { key: 'S', label: 'S 级' },
                  { key: 'A', label: 'A 级+' },
                  { key: 'B', label: 'B 级+' },
                ] as Array<{ key: 'S' | 'A' | 'B'; label: string }>
              ).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  className={`monitor-seg-btn ${minTier === opt.key ? 'is-active' : ''}`}
                  aria-pressed={minTier === opt.key}
                  onClick={() => setMinTier(opt.key)}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            <div className="monitor-util-group">
              {xauSources.length > 1 && (
                <select
                  aria-label="实时数据源"
                  className="monitor-compact-select"
                  value={datasourceId}
                  onChange={(e) => setDatasourceId(e.target.value)}
                >
                  {xauSources.map((ds) => (
                    <option key={ds.id ?? ds.name} value={ds.id ?? ''}>
                      {shortDatasourceLabel(ds)}
                    </option>
                  ))}
                </select>
              )}
              <select
                aria-label="自动刷新间隔"
                className="monitor-compact-select monitor-poll-select"
                value={pollSec}
                onChange={(e) => setPollSec(Number(e.target.value))}
              >
                <option value={15}>15s</option>
                <option value={30}>30s</option>
                <option value={60}>60s</option>
                <option value={0}>手动</option>
              </select>
              <button
                type="button"
                className="monitor-refresh-btn"
                disabled={refreshing || loading}
                onClick={() => void fetchBoard({ force: true })}
                title="立即重新拉取最新行情并刷新"
              >
                {refreshing ? '刷新中…' : '↻ 刷新'}
              </button>
            </div>
          </div>
        </div>

        {/* Integrated Filter & Pinned Sub-Bar */}
        <div className="monitor-subbar">
          <div className="monitor-seg monitor-filter-seg" role="group" aria-label="按持仓状态筛选策略">
            {(
              [
                { key: 'LIVE6', label: 'A+B 实盘 6 腿', count: live6Count, dot: 'dot-core5' },
                { key: 'TEAM_A', label: 'A 组主力', count: teamACount, dot: 'dot-s' },
                { key: 'TEAM_B', label: 'B 组 S4', count: teamBCount, dot: 'dot-long' },
                { key: 'CORE5', label: '核心 5 腿', count: core5Count, dot: 'dot-core5' },
                {
                  key: 'ACTIONABLE',
                  label: '可跟买点',
                  count: summary?.fresh_actionable_count ?? 0,
                  dot: 'dot-long',
                },
                { key: 'ALL', label: '全部', count: summary?.total_count ?? 0, dot: '' },
                { key: 'LONG', label: '做多', count: summary?.long_count ?? 0, dot: 'dot-long' },
                { key: 'SHORT', label: '做空', count: summary?.short_count ?? 0, dot: 'dot-short' },
                { key: 'FLAT', label: '空仓', count: summary?.flat_count ?? 0, dot: 'dot-flat' },
                { key: 'S_ONLY', label: 'S 级', count: summary?.s_tier_total ?? 0, dot: 'dot-s' },
              ] as Array<{ key: TileFilter; label: string; count: number; dot: string }>
            ).map((opt) => (
              <button
                key={opt.key}
                type="button"
                className={`monitor-seg-btn ${filter === opt.key ? 'is-active' : ''}`}
                aria-pressed={filter === opt.key}
                onClick={() => setFilter(opt.key)}
              >
                {opt.dot && <span className={`seg-dot ${opt.dot}`} aria-hidden="true" />}
                <span>{opt.label}</span>
                <span className="seg-cnt mono">{opt.count}</span>
              </button>
            ))}
          </div>

          <div className="monitor-pin-bar">
            {(summary?.family_dedup_count ?? 0) > 0 && (
              <button
                type="button"
                className={`monitor-dedup-toggle ${hideSiblings ? 'is-active' : ''}`}
                aria-pressed={hideSiblings}
                onClick={() => setHideSiblings((prev) => !prev)}
                title="同骨架家族策略已自动按 1/N 降权并后置；开启后可隐藏同构克隆卡"
              >
                {hideSiblings
                  ? `已隐藏 ${summary?.family_dedup_count} 套同构`
                  : `隐藏同构 (${summary?.family_dedup_count})`}
              </button>
            )}
            {pinnedIds.map((sid) => (
              <span key={sid} className="monitor-pin-chip">
                ★ {strategyNameMap.get(sid) ?? sid}
                <button
                  type="button"
                  className="pin-remove-btn"
                  aria-label={`移除自选 ${strategyNameMap.get(sid) ?? sid}`}
                  onClick={() => removePinned(sid)}
                >
                  ×
                </button>
              </span>
            ))}
            {pinCandidates.length > 0 && (
              <select
                aria-label="添加自选置顶策略"
                className="monitor-compact-select monitor-pin-select"
                value=""
                onChange={(e) => {
                  if (e.target.value) addPinned(e.target.value);
                }}
              >
                <option value="">+ 加自选</option>
                {pinCandidates.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>
            )}
            {onOpenLeaderboard && (
              <button type="button" className="monitor-text-link" onClick={onOpenLeaderboard}>
                排行榜 →
              </button>
            )}
          </div>
        </div>
      </section>

      {error && (
        <div className="card monitor-error-banner" role="alert">
          <strong>监控大屏加载失败：</strong>
          <span>{error}</span>
          <button type="button" className="btn" onClick={() => void fetchBoard({ force: true })}>
            重试
          </button>
        </div>
      )}

      {/* P1: Macro Event Red/Yellow/Green Guard & Upcoming Gold Catalysts */}
      {summary && (
        <section
          className={`card monitor-macro-bar guard-${macroLevel.toLowerCase()}`}
          role="status"
          aria-label="黄金宏观事件红黄灯风控守卫"
        >
          <div className="macro-guard-main">
            <span className={`macro-light light-${macroLevel.toLowerCase()}`} aria-hidden="true">
              {macroLevel === 'RED' ? '🔴 红灯禁开' : macroLevel === 'YELLOW' ? '🟡 黄灯戒备' : '🟢 绿灯常规'}
            </span>
            <div className="macro-guard-text">
              <strong>{summary.macro_guard_title ?? '宏观窗口正常'}</strong>
              {summary.macro_guard_detail && <span>{summary.macro_guard_detail}</span>}
            </div>
            {onOpenMacroCalendar && (
              <button
                type="button"
                className="monitor-text-link macro-open-link"
                onClick={onOpenMacroCalendar}
              >
                完整时间轴 →
              </button>
            )}
          </div>

          {summary.upcoming_macro_events && summary.upcoming_macro_events.length > 0 && (
            <div className="macro-event-strip">
              {summary.upcoming_macro_events.slice(0, 3).map((ev) => (
                <div
                  key={`${ev.code}-${ev.release_time_utc}`}
                  className={`macro-ev-chip ev-${ev.guard_level.toLowerCase()}`}
                  title={ev.guidance}
                >
                  <span className={`ev-impact impact-${ev.impact.toLowerCase()}`}>
                    {ev.impact === 'CRITICAL' ? '核弹' : '高危'}
                  </span>
                  <strong className="ev-title">{ev.title}</strong>
                  <span className="ev-time mono">
                    {formatBeijingShort(ev.release_time_utc)} BJT
                  </span>
                  <span className="ev-countdown mono">
                    {formatMacroCountdownZh(ev.minutes_until)}
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {summary?.risk_alerts && summary.risk_alerts.length > 0 && (
        <div className="monitor-risk-stack" role="status" aria-label="时段与宏观数据风险提示">
          {summary.risk_alerts.map((alert) => (
            <div
              key={`${alert.code}-${alert.title}`}
              className={`card monitor-risk-banner severity-${alert.severity}`}
            >
              <span className="risk-icon" aria-hidden="true">
                {alert.severity === 'danger' ? '🚨' : '⚠️'}
              </span>
              <div className="risk-body">
                <strong>{alert.title}</strong>
                <span>{alert.detail}</span>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Main Split Workspace: Left Strategy Matrix & Right Sidebar Start Flush */}
      <div className="monitor-layout">
        <section className="monitor-grid-section" aria-label="策略实时监控矩阵">

          {loading && !board ? (
            <div className="monitor-grid">
              {Array.from({ length: 16 }).map((_, idx) => (
                <div key={idx} className="monitor-tile monitor-tile-skeleton" aria-hidden="true">
                  <div className="skel-line skel-sm" />
                  <div className="skel-line skel-lg" />
                  <div className="skel-line skel-md" />
                </div>
              ))}
            </div>
          ) : visibleTiles.length === 0 ? (
            <div className="card monitor-empty">
              当前筛选条件下暂无匹配策略（共监控 {board?.tiles.length ?? 0} 个 A 级以上策略）。
            </div>
          ) : (
            <div className="monitor-grid">
              {visibleTiles.map((tile) => {
                const stateCls =
                  tile.position_state === 'LONG'
                    ? 'state-long'
                    : tile.position_state === 'SHORT'
                      ? 'state-short'
                      : 'state-flat';
                const stateText =
                  tile.position_state === 'LONG'
                    ? '做多 LONG'
                    : tile.position_state === 'SHORT'
                      ? '做空 SHORT'
                      : '空仓 FLAT';
                const pnlCls =
                  tile.unrealized_pts == null
                    ? ''
                    : tile.unrealized_pts >= 0
                      ? 'pos'
                      : 'neg';

                const chaseStatus = tile.chase_status ?? 'FLAT';
                const isChaseBlocked =
                  chaseStatus === 'DO_NOT_CHASE' || chaseStatus === 'MACRO_BLOCKED';
                const chaseBadgeCls =
                  chaseStatus === 'FRESH_ENTRY'
                    ? 'chase-fresh'
                    : chaseStatus === 'PULLBACK_OK'
                      ? 'chase-pullback'
                      : chaseStatus === 'MACRO_BLOCKED'
                        ? 'chase-blocked'
                        : chaseStatus === 'DO_NOT_CHASE'
                          ? 'chase-stale'
                          : '';

                return (
                  <article
                    key={tile.strategy_id}
                    className={`monitor-tile ${stateCls} ${tile.family_role === 'SIBLING' ? 'is-family-sibling' : ''} ${isChaseBlocked ? 'is-chase-stale' : ''} ${chaseStatus === 'FRESH_ENTRY' ? 'is-chase-fresh' : ''}`}
                  >
                    <button
                      type="button"
                      className="monitor-tile-btn"
                      onClick={() => jumpToLiveFromTile(tile)}
                      aria-label={`进入 ${tile.strategy_name} 实时看盘，当前状态：${stateText}`}
                    >
                      {/* Row 1: Rank + Tier + Name + TF */}
                      <header className="tile-head">
                        <div className="tile-head-left">
                          <span className="tile-rank">#{tile.rank}</span>
                          <span className={`tile-tier tier-${tile.tier.toLowerCase()}`}>
                            {tile.tier}
                          </span>
                          {(tile.is_core5 || CORE5_SET.has(tile.strategy_id)) && (
                            <span className="tile-core5-badge" title={`实盘核心5腿 · WF-ERC 权重 ${tile.core5_weight_pct ?? ''}%`}>
                              核心5腿
                            </span>
                          )}
                          {tile.pinned && (
                            <span className="tile-pin-star" title="自选常驻监控">
                              ★
                            </span>
                          )}
                          <h3 className="tile-name" title={tile.strategy_name}>
                            {tile.strategy_name}
                          </h3>
                        </div>
                        <div className="tile-head-right">
                          {tile.family_role === 'SIBLING' && (
                            <span
                              className="tile-sibling-badge"
                              title={`同构家族：${tile.family_label ?? ''} · 共识投票降权为 ${Math.round((tile.vote_weight ?? 1) * 100)}%`}
                            >
                              同构降权
                            </span>
                          )}
                          {tile.position_state !== 'FLAT' && tile.chase_label && (
                            <span
                              className={`tile-chase-badge ${chaseBadgeCls}`}
                              title={tile.chase_reason || tile.chase_label}
                            >
                              {tile.chase_label}
                            </span>
                          )}
                          <span className="tile-tf">{tile.timeframe}</span>
                        </div>
                      </header>

                      {/* Row 2: Direction Hero + Floating PnL */}
                      <div className="tile-status-row">
                        <span className={`tile-state-pill ${stateCls}`}>{stateText}</span>
                        {tile.position_state !== 'FLAT' && tile.unrealized_pts != null ? (
                          <span className={`tile-pnl mono ${pnlCls}`}>
                            {tile.unrealized_pts >= 0 ? '+' : ''}
                            {tile.unrealized_pts.toFixed(1)}
                            <small>
                              {' '}
                              ({tile.unrealized_pct != null && tile.unrealized_pct >= 0 ? '+' : ''}
                              {tile.unrealized_pct?.toFixed(2)}%)
                            </small>
                          </span>
                        ) : (
                          <span className="tile-last-act">
                            {tile.last_action
                              ? `${actionLabelZh(tile.last_action)} ${formatBeijingShort(tile.last_action_time).slice(6)}`
                              : '等待信号'}
                          </span>
                        )}
                      </div>

                      {/* Row 2.5: Explicit P0 Anti-Chase / Fresh Entry Strip */}
                      {tile.position_state !== 'FLAT' && tile.chase_reason && (
                        <div className={`tile-chase-strip ${chaseBadgeCls}`}>
                          {isChaseBlocked ? '⛔ ' : '✅ '}
                          {tile.chase_reason}
                        </div>
                      )}

                      {/* Row 3: Telemetry (Entry / SL + Distance / Bars held or Forming Hint) */}
                      <div className="tile-telemetry">
                        {tile.position_state !== 'FLAT' ? (
                          <>
                            <div className="tile-kv">
                              <span>入场</span>
                              <strong className="mono">{tile.entry_price?.toFixed(2) ?? '--'}</strong>
                            </div>
                            <div className="tile-kv">
                              <span>止损参考</span>
                              <strong className="mono">
                                {tile.suggested_sl?.toFixed(2) ?? '--'}
                                {tile.sl_distance_pts != null && (
                                  <small className="tile-sl-dist">
                                    {' '}
                                    (${Math.abs(tile.sl_distance_pts).toFixed(0)})
                                  </small>
                                )}
                              </strong>
                            </div>
                            <div className="tile-kv">
                              <span>持仓 / 偏离</span>
                              <strong className="mono">
                                {tile.bars_held}根
                                {tile.drift_atr != null &&
                                  ` · ${tile.drift_atr >= 0 ? '+' : ''}${tile.drift_atr.toFixed(1)}A`}
                              </strong>
                            </div>
                          </>
                        ) : tile.forming_hint ? (
                          <div className="tile-forming" title={tile.forming_hint}>
                            ⚡ {tile.forming_hint}
                          </div>
                        ) : (
                          <div className="tile-idle-desc">
                            <span>{tile.archetype_label}</span>
                            <span>综合 {tile.composite_score.toFixed(1)} 分</span>
                          </div>
                        )}
                      </div>

                      {/* Row 4: Footer metrics & jump cue */}
                      <footer className="tile-foot">
                        <span className="tile-foot-meta">
                          夏普 {tile.sharpe.toFixed(2)} · 收益 {tile.total_return_pct >= 0 ? '+' : ''}
                          {tile.total_return_pct.toFixed(0)}%
                          {tile.has_ea && <em className="tile-ea-tag">EA</em>}
                        </span>
                        <span className="tile-jump-cue" aria-hidden="true">
                          看盘 →
                        </span>
                      </footer>
                    </button>
                    {onOpenStrategyGuide && (
                      <div className="tile-guide-bar">
                        <button
                          type="button"
                          className="tile-guide-btn"
                          onClick={() => onOpenStrategyGuide(tile.strategy_id)}
                        >
                          查看原理拆解 →
                        </button>
                      </div>
                    )}
                  </article>
                );
              })}
            </div>
          )}
        </section>

        {/* Right Sidebar: 6-Layer Quantitative Consensus & Market Judgment Panel */}
        <aside className="monitor-sidebar" aria-label="市场研判与状态梳理">
          {!summary ? (
            <div className="card monitor-side-card">正在聚合全部入围策略实时信号与市场结构…</div>
          ) : (
            <>
              {/* P0: Core-5 WF-ERC Net Exposure & Actionable Reality Check */}
              <section className="card monitor-side-card monitor-core5-card">
                <div className="side-head-row">
                  <span className="side-title">🛡️ 核心 5 腿实盘净敞口</span>
                  <span className="side-hint">剔除多策略回声室</span>
                </div>

                <div className="core5-summary-row">
                  <div>
                    <div
                      className={`core5-net-num mono ${
                        (summary.core5_net_exposure_pct ?? 0) > 5
                          ? 'pos'
                          : (summary.core5_net_exposure_pct ?? 0) < -5
                            ? 'neg'
                            : ''
                      }`}
                    >
                      {(summary.core5_net_exposure_pct ?? 0) >= 0 ? '+' : ''}
                      {(summary.core5_net_exposure_pct ?? 0).toFixed(1)}%
                    </div>
                    <div className="consensus-sub">
                      WF-ERC 加权净方向（{summary.core5_long_count ?? 0} 多 /{' '}
                      {summary.core5_short_count ?? 0} 空 / {summary.core5_flat_count ?? 0} 平）
                    </div>
                  </div>
                  <div className="core5-chase-counts">
                    <span className="chase-cnt-pill is-fresh">
                      可跟 <strong>{summary.fresh_actionable_count ?? 0}</strong>
                    </span>
                    <span className="chase-cnt-pill is-stale">
                      禁追 <strong>{summary.do_not_chase_count ?? 0}</strong>
                    </span>
                  </div>
                </div>
              </section>

              {/* P0: Manual Trade Risk & Lot-Size Guard Calculator */}
              <section className="card monitor-side-card monitor-calc-card">
                <div className="side-head-row">
                  <span className="side-title">⚖️ 防重仓手动下单计算器</span>
                  <span className={`calc-guard-pill guard-${macroLevel.toLowerCase()}`}>
                    {macroLevel === 'RED'
                      ? '红灯禁开'
                      : macroLevel === 'YELLOW'
                        ? '黄灯自动半仓'
                        : '按止损定手'}
                  </span>
                </div>

                <div className="calc-input-grid">
                  <label className="calc-field">
                    <span>账户净值 (USD)</span>
                    <input
                      type="number"
                      min={1000}
                      step={1000}
                      value={manualEquity}
                      onChange={(e) => {
                        const v = Number(e.target.value);
                        if (Number.isFinite(v) && v >= 0) setManualEquity(v);
                      }}
                    />
                  </label>
                  <label className="calc-field">
                    <span>单笔上限风险 (%)</span>
                    <input
                      type="number"
                      min={0.1}
                      max={3}
                      step={0.1}
                      value={manualRiskPct}
                      onChange={(e) => {
                        const v = Number(e.target.value);
                        if (Number.isFinite(v) && v > 0 && v <= 5) setManualRiskPct(v);
                      }}
                    />
                  </label>
                </div>

                <label className="calc-field calc-select-field">
                  <span>参考止损来源（当前 ATR {board?.atr_value.toFixed(1) ?? '--'}）</span>
                  <select
                    value={calcTile?.strategy_id ?? ''}
                    onChange={(e) => setCalcStrategyId(e.target.value)}
                  >
                    {(board?.tiles ?? [])
                      .filter((t) => t.is_core5 || CORE5_SET.has(t.strategy_id) || t.chase_status === 'FRESH_ENTRY')
                      .map((t) => (
                        <option key={t.strategy_id} value={t.strategy_id}>
                          {t.strategy_name}（{t.position_state === 'FLAT' ? '默认2.5ATR' : `SL ${t.suggested_sl?.toFixed(1) ?? '--'}`}）
                        </option>
                      ))}
                  </select>
                </label>

                <div className="calc-result-row">
                  <div className="calc-res-box">
                    <span>最大手数 (XAU)</span>
                    <strong className="mono">
                      {macroLevel === 'RED' ? '0.00 手' : `${calcMaxLots.toFixed(2)} 手`}
                    </strong>
                  </div>
                  <div className="calc-res-box">
                    <span>止损距离</span>
                    <strong className="mono">${calcSlDistUsd.toFixed(1)}</strong>
                  </div>
                  <div className="calc-res-box">
                    <span>止损最大亏</span>
                    <strong className="mono neg">
                      ${macroLevel === 'RED' ? '0' : (calcMaxLots * calcSlDistUsd * 100).toFixed(0)}
                    </strong>
                  </div>
                </div>
                {calcTile?.chase_status === 'DO_NOT_CHASE' && (
                  <div className="calc-warn-line">
                    ⛔ 所选策略当前为存量老单（{calcTile.chase_reason}），仅供核对止损，不建议现价追单。
                  </div>
                )}
              </section>

              {/* Layer 1: Score-Weighted Consensus Thermometer & S-Tier Alignment */}
              <section className="card monitor-side-card">
                <div className="side-head-row">
                  <span className="side-title">市场量化共识研判</span>
                  <span className={`regime-badge ${consensusClass}`}>{summary.regime_label}</span>
                </div>

                <div className="consensus-score-row">
                  <div>
                    <div className={`consensus-big-num mono ${consensusClass}`}>
                      {summary.weighted_consensus >= 0 ? '+' : ''}
                      {summary.weighted_consensus.toFixed(1)}
                    </div>
                    <div className="consensus-sub">
                      {summary.family_dedup_count && summary.family_dedup_count > 0
                        ? `同构去重加权（等效 ${summary.effective_strategy_count ?? summary.total_count} 套独立策略）`
                        : 'S/A 加权多空共识分（-100 ~ +100）'}
                    </div>
                  </div>
                  <div className="consensus-trio">
                    <span className="trio-item pos">
                      <strong>{summary.long_count}</strong> 多
                    </span>
                    <span className="trio-item neg">
                      <strong>{summary.short_count}</strong> 空
                    </span>
                    <span className="trio-item muted">
                      <strong>{summary.flat_count}</strong> 平
                    </span>
                  </div>
                </div>

                <div className="consensus-gauge" aria-label={`多空共识刻度 ${summary.weighted_consensus}`}>
                  <div className="consensus-gauge-track">
                    <div className="consensus-gauge-mid" />
                    <div
                      className={`consensus-gauge-thumb ${consensusClass}`}
                      style={{ left: `${consensusPct}%` }}
                    />
                  </div>
                  <div className="consensus-gauge-labels">
                    <span>强空 -100</span>
                    <span>震荡 0</span>
                    <span>强多 +100</span>
                  </div>
                </div>

                <div className="s-tier-strip">
                  <span className="tile-tier tier-s">S 级核心</span>
                  <span>
                    {summary.s_tier_total} 强对齐：
                    <strong className="pos"> {summary.s_tier_long} 多</strong> /
                    <strong className="neg"> {summary.s_tier_short} 空</strong> /
                    <span> {summary.s_tier_flat} 平</span>
                  </span>
                </div>
              </section>

              {/* Layer 2: Fast 15m/30m Early-Warning Scout Radar (Dual-Frequency Resonance) */}
              {summary.short_term_radar && (
                <section className="card monitor-side-card monitor-radar-card">
                  <div className="side-head-row">
                    <span className="side-title">⚡ 短周期先遣雷达（15m / 30m）</span>
                    <span
                      className={`radar-badge radar-${summary.short_term_radar.alignment_code.toLowerCase()}`}
                    >
                      {summary.short_term_radar.alignment_label}
                    </span>
                  </div>

                  {!summary.short_term_radar.available ? (
                    <div className="side-empty">{summary.short_term_radar.note}</div>
                  ) : (
                    <>
                      <p className="radar-diag">{summary.short_term_radar.diagnosis}</p>
                      <div className="radar-list">
                        {summary.short_term_radar.scouts.map((sc) => {
                          const stCls =
                            sc.position_state === 'LONG'
                              ? 'state-long'
                              : sc.position_state === 'SHORT'
                                ? 'state-short'
                                : 'state-flat';
                          const stTxt =
                            sc.position_state === 'LONG'
                              ? '多'
                              : sc.position_state === 'SHORT'
                                ? '空'
                                : '平';
                          return (
                            <button
                              key={`${sc.strategy_id}-${sc.timeframe}`}
                              type="button"
                              className="radar-row"
                              onClick={() => jumpToLiveFromScout(sc)}
                              title={`点击进入 ${sc.strategy_name} (${sc.timeframe}) 实时看盘`}
                            >
                              <span className="radar-tf mono">{sc.timeframe}</span>
                              <span className="radar-name">{sc.short_label}</span>
                              <span className={`radar-state ${stCls}`}>
                                {stTxt}
                                {sc.is_fresh_signal && <em>NEW</em>}
                              </span>
                              <span
                                className={`radar-pts mono ${
                                  sc.unrealized_pts == null
                                    ? 'muted'
                                    : sc.unrealized_pts >= 0
                                      ? 'pos'
                                      : 'neg'
                                }`}
                              >
                                {sc.position_state !== 'FLAT' && sc.unrealized_pts != null
                                  ? `${sc.unrealized_pts >= 0 ? '+' : ''}${sc.unrealized_pts.toFixed(1)} · ${sc.bars_held}根`
                                  : '待机'}
                              </span>
                            </button>
                          );
                        })}
                      </div>
                    </>
                  )}
                </section>
              )}

              {/* Layer 3: 5 Heterogeneous Strategy Archetypes */}
              <section className="card monitor-side-card">
                <div className="side-head-row">
                  <span className="side-title">异构流派共振拆解</span>
                  <span className="side-hint">看清结构同步还是分歧</span>
                </div>
                <div className="archetype-list">
                  {summary.archetypes.map((a) => {
                    const lPct = a.total_count > 0 ? (a.long_count / a.total_count) * 100 : 0;
                    const sPct = a.total_count > 0 ? (a.short_count / a.total_count) * 100 : 0;
                    return (
                      <div key={a.key} className="archetype-row">
                        <div className="archetype-top">
                          <span className="archetype-name">{a.label}</span>
                          <span className={`archetype-insight bias-${a.bias.toLowerCase()}`}>
                            {a.insight}
                          </span>
                        </div>
                        <div className="archetype-bar" title={`多 ${a.long_count} / 空 ${a.short_count} / 平 ${a.flat_count}`}>
                          {lPct > 0 && <div className="bar-seg-long" style={{ width: `${lPct}%` }} />}
                          {sPct > 0 && <div className="bar-seg-short" style={{ width: `${sPct}%` }} />}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </section>

              {/* Layer 3 & 4: Freshness / Health & Protective SL Clusters */}
              <section className="card monitor-side-card">
                <div className="side-head-row">
                  <span className="side-title">持仓健康度 & 关键防守带</span>
                  <span className={`crowd-tag crowd-${summary.crowding_level.toLowerCase()}`}>
                    {summary.crowding_label}
                  </span>
                </div>

                <div className="health-grid">
                  <div className="health-box">
                    <span className="health-lbl">平均持仓时长</span>
                    <strong className="health-val mono">
                      {summary.holding_count > 0 ? `${summary.avg_bars_held.toFixed(1)} 根` : '--'}
                    </strong>
                  </div>
                  <div className="health-box">
                    <span className="health-lbl">持仓浮盈占比</span>
                    <strong
                      className={`health-val mono ${
                        summary.holding_count === 0
                          ? ''
                          : summary.profitable_count / summary.holding_count >= 0.5
                            ? 'pos'
                            : 'neg'
                      }`}
                    >
                      {summary.holding_count > 0
                        ? `${summary.profitable_count}/${summary.holding_count} 盈`
                        : '0/0'}
                    </strong>
                  </div>
                  <div className="health-box">
                    <span className="health-lbl">盘中试探预警</span>
                    <strong className="health-val mono">{summary.forming_alert_count} 套</strong>
                  </div>
                </div>

                {(summary.long_sl_cluster || summary.short_sl_cluster) && (
                  <div className="sl-clusters">
                    {summary.long_sl_cluster && (
                      <div className="sl-cluster-box sl-long">
                        <div className="sl-cluster-head">
                          <span>多头集中止损带（下方关键防守）</span>
                          <strong>{summary.long_sl_cluster.count} 策略</strong>
                        </div>
                        <div className="sl-cluster-val mono">
                          {summary.long_sl_cluster.min_price.toFixed(2)} ~{' '}
                          {summary.long_sl_cluster.max_price.toFixed(2)}
                          <small>
                            （中位 {summary.long_sl_cluster.median_price.toFixed(2)} · 距现价{' '}
                            {summary.long_sl_cluster.distance_pts >= 0 ? '+' : ''}
                            {summary.long_sl_cluster.distance_pts.toFixed(1)}）
                          </small>
                        </div>
                      </div>
                    )}
                    {summary.short_sl_cluster && (
                      <div className="sl-cluster-box sl-short">
                        <div className="sl-cluster-head">
                          <span>空头集中止损带（上方轧空阻力）</span>
                          <strong>{summary.short_sl_cluster.count} 策略</strong>
                        </div>
                        <div className="sl-cluster-val mono">
                          {summary.short_sl_cluster.min_price.toFixed(2)} ~{' '}
                          {summary.short_sl_cluster.max_price.toFixed(2)}
                          <small>
                            （中位 {summary.short_sl_cluster.median_price.toFixed(2)} · 距现价{' '}
                            {summary.short_sl_cluster.distance_pts >= 0 ? '+' : ''}
                            {summary.short_sl_cluster.distance_pts.toFixed(1)}）
                          </small>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </section>

              {/* Layer 5: Actionable Synthesis Takeaways + Optional AI Macro Review */}
              <section className="card monitor-side-card">
                <div className="side-head-row">
                  <span className="side-title">操盘研判简报</span>
                  <button
                    type="button"
                    className="btn monitor-ai-btn"
                    disabled={aiLoading}
                    onClick={() => void handleRunAiReview()}
                  >
                    {aiLoading ? 'AI 研判中…' : '🤖 AI 综合复核'}
                  </button>
                </div>

                <ul className="takeaway-list">
                  {summary.takeaways.map((line, i) => (
                    <li key={i}>{line}</li>
                  ))}
                </ul>

                {aiReview && (
                  <div className="ai-review-box">
                    <div className="ai-review-head">
                      <strong>StartLux AI 宏观复核</strong>
                      <span className="mono">{aiReview.latency_ms.toFixed(0)}ms</span>
                    </div>
                    <p>{aiReview.summary}</p>
                  </div>
                )}
                {aiError && <div className="ai-error-note">{aiError}</div>}
              </section>

              {/* Layer 6: Recent Cross-Strategy Transitions Feed */}
              <section className="card monitor-side-card">
                <div className="side-head-row">
                  <span className="side-title">最新变盘时间轴</span>
                  <span className="side-hint">点击跳转看盘</span>
                </div>
                {summary.recent_transitions.length === 0 ? (
                  <div className="side-empty">近期暂无新信号切换</div>
                ) : (
                  <div className="transition-feed">
                    {summary.recent_transitions.map((ev, idx) => (
                      <button
                        key={`${ev.strategy_id}-${ev.timestamp}-${idx}`}
                        type="button"
                        className="transition-item"
                        onClick={() => jumpToLiveFromEvent(ev)}
                      >
                        <span className="tr-time mono">{formatBeijingShort(ev.timestamp)}</span>
                        <span className={`tr-act act-${ev.action.toLowerCase()}`}>
                          {actionLabelZh(ev.action)}
                        </span>
                        <span className="tr-name" title={ev.strategy_name}>
                          {ev.strategy_name}
                        </span>
                        <span className="tr-px mono">@ {ev.price.toFixed(1)}</span>
                      </button>
                    ))}
                  </div>
                )}
              </section>
            </>
          )}
        </aside>
      </div>
    </div>
  );
}
