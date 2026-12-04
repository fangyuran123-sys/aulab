import { useEffect, useMemo, useState } from 'react';
import { api } from '../api/client';
import type {
  ArenaRequestPayload,
  ArenaRunDetail,
  DataSourceMapping,
  DataSourcePreview,
  InstrumentCode,
  InstrumentSpec,
  LeaderboardEntry,
  LiveChartPreset,
  RollAdjustMethod,
  TradingCostModel,
} from '../api/types';
import type { WorkbenchPreset } from './SweepView';

interface Props {
  instruments: InstrumentSpec[];
  datasources: DataSourceMapping[];
  onApplyToWorkbench: (preset: WorkbenchPreset) => void;
  onApplyToLive: (preset: LiveChartPreset) => void;
  onOpenReport: (runId: string) => void;
}

type RankMode = 'composite' | 'sharpe' | 'ret_mdd' | 'return';
type ScopeMode = 'arena' | 'all_best';

interface ScoredRow {
  entry: LeaderboardEntry;
  retMdd: number;
  sharpe: number;
  pf: number;
  compositeScore: number;
  tier: 'S' | 'A' | 'B' | 'C';
  variantCount: number;
}

const RANK_MODES: Array<{ key: RankMode; label: string; hint: string }> = [
  { key: 'composite', label: '综合排名', hint: '夏普 40% + 收益回撤比 30% + 总收益 20% + 盈亏比 10%' },
  { key: 'sharpe', label: '按夏普', hint: '单位波动下的风险调整收益（夏普比率）' },
  { key: 'ret_mdd', label: '按收益回撤比', hint: '总收益率 / 最大回撤，衡量抗回撤赚钱效率' },
  { key: 'return', label: '按总收益率', hint: '回测区间累计总收益率从高到低' },
];

const SOURCE_LABELS: Record<LeaderboardEntry['source_type'], string> = {
  arena: '同口径打擂',
  sweep: '参数寻优',
  backtest: '单次回测',
};

function calcRetMdd(entry: LeaderboardEntry): number {
  const mdd = entry.metrics.max_drawdown_pct;
  const ret = entry.metrics.total_return_pct;
  if (mdd <= 0.0001) {
    return ret > 0 ? ret : 0;
  }
  return ret / mdd;
}

function rankValueForMode(entry: LeaderboardEntry, mode: Exclude<RankMode, 'composite'>): number {
  if (mode === 'sharpe') return entry.metrics.sharpe_ratio ?? -99;
  if (mode === 'ret_mdd') return calcRetMdd(entry);
  return entry.metrics.total_return_pct;
}

function percentileScore(values: number[], target: number): number {
  if (values.length <= 1) return 50;
  let less = 0;
  let equal = 0;
  for (const v of values) {
    if (v < target) less += 1;
    else if (v === target) equal += 1;
  }
  return ((less + 0.5 * equal) / values.length) * 100;
}

function assignTier(score: number, retPct: number, sharpe: number): 'S' | 'A' | 'B' | 'C' {
  if (retPct <= 0 || sharpe <= 0) return 'C';
  if (score >= 78 && sharpe >= 0.6) return 'S';
  if (score >= 55 && sharpe >= 0.35) return 'A';
  if (score >= 30) return 'B';
  return 'C';
}

function cleanStrategyTitle(entry: LeaderboardEntry): string {
  const base = (entry.strategy_name || entry.label || entry.strategy_id).trim();
  return base.replace(/\s*\(默认参数\)\s*$/u, '');
}

function formatPrimaryMetric(row: ScoredRow, mode: RankMode): { value: string; label: string; cls: string } {
  switch (mode) {
    case 'sharpe':
      return {
        value: Number.isFinite(row.sharpe) ? row.sharpe.toFixed(3) : '--',
        label: '夏普比率',
        cls: row.sharpe >= 0 ? 'pos' : 'neg',
      };
    case 'ret_mdd':
      return {
        value: `${row.retMdd.toFixed(2)}x`,
        label: '收益回撤比',
        cls: row.retMdd >= 0 ? 'pos' : 'neg',
      };
    case 'return':
      return {
        value: `${row.entry.metrics.total_return_pct >= 0 ? '+' : ''}${row.entry.metrics.total_return_pct.toFixed(2)}%`,
        label: '总收益率',
        cls: row.entry.metrics.total_return_pct >= 0 ? 'pos' : 'neg',
      };
    case 'composite':
    default:
      return {
        value: `${row.compositeScore.toFixed(1)} 分`,
        label: '综合评分',
        cls: row.entry.metrics.total_return_pct >= 0 ? 'pos' : 'neg',
      };
  }
}

export function LeaderboardView({
  instruments,
  datasources,
  onApplyToWorkbench,
  onApplyToLive,
  onOpenReport,
}: Props) {
  const [entries, setEntries] = useState<LeaderboardEntry[]>([]);
  const [arenaDetail, setArenaDetail] = useState<ArenaRunDetail | null>(null);
  const [activeArenaId, setActiveArenaId] = useState<string | null>(null);
  const [showArenaPanel, setShowArenaPanel] = useState<boolean>(false);

  const [instrument, setInstrument] = useState<InstrumentCode>('XAU');
  const [datasourceId, setDatasourceId] = useState<string>('');
  const [contractMode, setContractMode] = useState<'continuous' | 'single'>('single');
  const [contract, setContract] = useState<string>('XAUUSD');
  const [contractInfos, setContractInfos] = useState<DataSourcePreview['contracts']>([]);
  const [rollAdjust, setRollAdjust] = useState<RollAdjustMethod>('backward_additive');
  const [timeframeMode, setTimeframeMode] = useState<ArenaRequestPayload['timeframe_mode']>('auto');
  const [startDate, setStartDate] = useState<string>('2020-01-01');
  const [endDate, setEndDate] = useState<string>('2026-06-30');
  const [multiStartCount, setMultiStartCount] = useState<number>(0);
  const [warmupBars, setWarmupBars] = useState<number>(250);
  const [costModel, setCostModel] = useState<TradingCostModel | null>(null);
  const [arenaError, setArenaError] = useState<string>('');

  const [rankMode, setRankMode] = useState<RankMode>('composite');
  const [scopeMode, setScopeMode] = useState<ScopeMode>('arena');
  const [instFilter, setInstFilter] = useState<'all' | InstrumentCode>('all');
  const [onlyPositive, setOnlyPositive] = useState<boolean>(false);
  const [expandedParams, setExpandedParams] = useState<Record<string, boolean>>({});

  async function refreshLeaderboard() {
    const data = await api.getLeaderboard();
    setEntries(data);
    const hasArena = data.some((e) => e.source_type === 'arena');
    if (!hasArena && data.length > 0) {
      setScopeMode('all_best');
    }
  }

  useEffect(() => {
    void refreshLeaderboard();
    void (async () => {
      try {
        const latest = await api.getLatestArena();
        if (latest) {
          setArenaDetail(latest);
          if (latest.status === 'pending' || latest.status === 'running') {
            setActiveArenaId(latest.id);
            setShowArenaPanel(true);
          }
        }
      } catch {
        // Ignore initial load issues.
      }
    })();
  }, []);

  useEffect(() => {
    const instSpec = instruments.find((i) => i.code === instrument);
    if (instSpec) {
      if (instrument === 'XAU') {
        setCostModel({
          initial_capital: 100000,
          margin_mode: 'rate',
          margin_rate: 0.05,
          fixed_margin: 0,
          contract_size: 10,
          commission_mode: 'ratio',
          commission_value: 0.0001,
          slippage_mode: 'bps',
          slippage_value: 1.0,
        });
      } else if (instrument === 'GC') {
        setCostModel({ ...instSpec.default_cost, margin_mode: 'fixed_per_lot', fixed_margin: 20000 });
      } else {
        setCostModel({ ...instSpec.default_cost });
      }
    }
    const instSources = datasources.filter((d) => d.instrument === instrument);
    const preferred =
      instSources.find((d) => d.id === 'xau-dukascopy-bid-1h') ??
      instSources.find((d) => d.source_timeframe === '1h') ??
      instSources[0];
    if (preferred?.id) {
      setDatasourceId(preferred.id);
    }
    setContractMode(instrument === 'XAU' ? 'single' : 'continuous');
  }, [instrument, instruments, datasources]);

  useEffect(() => {
    if (!datasourceId) return;
    void (async () => {
      try {
        const prev = await api.previewDatasource(datasourceId);
        setContractInfos(prev.contracts);
        const list = prev.contracts.map((c) => c.contract);
        if (list.length > 0 && !list.includes(contract)) {
          setContract(list[0]);
        }
      } catch {
        setContractInfos([]);
      }
    })();
  }, [datasourceId]);

  useEffect(() => {
    if (!activeArenaId) return;
    let stopped = false;
    const poll = async () => {
      try {
        const d = await api.getArenaDetail(activeArenaId);
        if (stopped) return;
        setArenaDetail(d);
        if (['succeeded', 'failed', 'cancelled'].includes(d.status)) {
          stopped = true;
          void refreshLeaderboard();
        }
      } catch {
        // Ignore transient poll errors.
      }
    };
    void poll();
    const timer = window.setInterval(() => {
      if (!stopped) void poll();
    }, 1000);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [activeArenaId]);

  async function handleRunArena() {
    if (!datasourceId) return;
    setArenaError('');
    try {
      const payload: ArenaRequestPayload = {
        instrument,
        datasource_id: datasourceId,
        contract_mode: contractMode,
        contract: contractMode === 'single' && contract ? contract : null,
        roll_adjust: rollAdjust,
        timeframe_mode: timeframeMode,
        start_time: `${startDate}T00:00:00Z`,
        end_time: `${endDate}T23:59:59Z`,
        multi_start_count: multiStartCount,
        warmup_bars: warmupBars,
        close_on_end: true,
        cost_override: costModel,
      };
      const res = await api.submitArena(payload);
      setActiveArenaId(res.arena_id);
      setScopeMode('arena');
    } catch (err) {
      setArenaError(String(err));
    }
  }

  // Deduplicate to ONE optimal (timeframe + params) row per strategy_id,
  // compute composite score & tier, and rank according to selected mode.
  const scoredRows = useMemo<ScoredRow[]>(() => {
    const basePool = entries.filter((e) => {
      if (scopeMode === 'arena' && e.source_type !== 'arena') return false;
      if (instFilter !== 'all' && e.instrument !== instFilter) return false;
      if (onlyPositive && e.metrics.total_return_pct <= 0) return false;
      return true;
    });

    // Pick single optimal (timeframe, params) record per strategy_id
    const grouped = new Map<string, LeaderboardEntry[]>();
    for (const item of basePool) {
      const key = item.strategy_id;
      const list = grouped.get(key);
      if (list) list.push(item);
      else grouped.set(key, [item]);
    }

    const winners: Array<{ entry: LeaderboardEntry; count: number }> = [];
    const pickMode: Exclude<RankMode, 'composite'> = rankMode === 'composite' ? 'sharpe' : rankMode;
    for (const [, list] of grouped) {
      const sorted = [...list].sort((a, b) => {
        const aHas = a.metrics.total_trades >= 5 ? 1 : 0;
        const bHas = b.metrics.total_trades >= 5 ? 1 : 0;
        if (bHas !== aHas) return bHas - aHas;
        const diff = rankValueForMode(b, pickMode) - rankValueForMode(a, pickMode);
        if (Math.abs(diff) > 1e-9) return diff;
        return b.metrics.total_return_pct - a.metrics.total_return_pct;
      });
      winners.push({ entry: sorted[0], count: list.length });
    }

    if (winners.length === 0) return [];

    const sharpes = winners.map((w) => w.entry.metrics.sharpe_ratio ?? -5);
    const retMdds = winners.map((w) => calcRetMdd(w.entry));
    const rets = winners.map((w) => w.entry.metrics.total_return_pct);
    const pfs = winners.map((w) => Math.min(w.entry.metrics.profit_factor ?? 0, 5));

    const scored: ScoredRow[] = winners.map(({ entry, count }) => {
      const sharpe = entry.metrics.sharpe_ratio ?? -5;
      const retMdd = calcRetMdd(entry);
      const pf = entry.metrics.profit_factor ?? 0;

      const sSharpe = percentileScore(sharpes, sharpe);
      const sRetMdd = percentileScore(retMdds, retMdd);
      const sRet = percentileScore(rets, entry.metrics.total_return_pct);
      const sPf = percentileScore(pfs, Math.min(pf, 5));

      // Penalize negative-return strategies so losing strategies never float near top
      const rawComposite = 0.4 * sSharpe + 0.3 * sRetMdd + 0.2 * sRet + 0.1 * sPf;
      const compositeScore =
        entry.metrics.total_return_pct <= 0 ? Math.min(rawComposite * 0.45, 29.9) : rawComposite;

      return {
        entry,
        retMdd,
        sharpe,
        pf,
        compositeScore,
        tier: assignTier(compositeScore, entry.metrics.total_return_pct, sharpe),
        variantCount: count,
      };
    });

    scored.sort((a, b) => {
      switch (rankMode) {
        case 'sharpe':
          return b.sharpe - a.sharpe || b.retMdd - a.retMdd;
        case 'ret_mdd':
          return b.retMdd - a.retMdd || b.sharpe - a.sharpe;
        case 'return':
          return b.entry.metrics.total_return_pct - a.entry.metrics.total_return_pct || b.sharpe - a.sharpe;
        case 'composite':
        default:
          return b.compositeScore - a.compositeScore || b.sharpe - a.sharpe;
      }
    });

    return scored;
  }, [entries, scopeMode, instFilter, onlyPositive, rankMode]);

  const arenaBenchmarkInfo = useMemo(() => {
    const first = scoredRows.find((r) => r.entry.source_type === 'arena')?.entry;
    if (!first) return null;
    return {
      instrument: first.instrument,
      contract: first.contract,
      start: first.start_time.slice(0, 10),
      end: first.end_time.slice(0, 10),
      capital: first.cost.initial_capital,
      contractSize: first.cost.contract_size,
      slip: `${first.cost.slippage_value} ${first.cost.slippage_mode}`,
    };
  }, [scoredRows]);

  const instDatasources = datasources.filter((d) => d.instrument === instrument);
  const runningArena = arenaDetail?.status === 'pending' || arenaDetail?.status === 'running';
  const activeRankMeta = RANK_MODES.find((m) => m.key === rankMode) ?? RANK_MODES[0];
  const top3 = scoredRows.slice(0, 3);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Top Toolbar: Ranking Switcher + Scope + Collapsible New Arena Button */}
      <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="lb-header-bar">
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <strong style={{ fontSize: 17 }}>全策略实力排行榜</strong>
              <span className="badge">一策略一席 · 最优周期与最优参数</span>
              <span style={{ fontSize: 12, color: 'var(--muted)' }}>共 {scoredRows.length} 个策略</span>
            </div>
            <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 3 }}>
              {scopeMode === 'arena' && arenaBenchmarkInfo
                ? `统一打擂基准：${arenaBenchmarkInfo.instrument}${arenaBenchmarkInfo.contract ? ` (${arenaBenchmarkInfo.contract})` : ''} · ${arenaBenchmarkInfo.start} ~ ${arenaBenchmarkInfo.end} · 初始资金 $${arenaBenchmarkInfo.capital.toLocaleString()} · 乘数 ${arenaBenchmarkInfo.contractSize} · 滑点 ${arenaBenchmarkInfo.slip}`
                : '跨来源历史最优：每个策略自动取当前维度表现最佳的一组「周期 + 参数」'}
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <div className="lb-scope-group" role="group" aria-label="数据视角">
              <button
                type="button"
                className={`lb-scope-btn ${scopeMode === 'arena' ? 'active' : ''}`}
                onClick={() => setScopeMode('arena')}
              >
                同口径打擂（推荐）
              </button>
              <button
                type="button"
                className={`lb-scope-btn ${scopeMode === 'all_best' ? 'active' : ''}`}
                onClick={() => setScopeMode('all_best')}
              >
                全库历史最优
              </button>
            </div>
            <button
              type="button"
              className={`btn ${showArenaPanel || runningArena ? 'btn-primary' : ''}`}
              onClick={() => setShowArenaPanel((v) => !v)}
            >
              {runningArena
                ? `打擂中 ${arenaDetail?.progress_done ?? 0}/${arenaDetail?.progress_total ?? 0}`
                : showArenaPanel
                  ? '收起打擂设置'
                  : '发起新一轮打擂'}
            </button>
          </div>
        </div>

        {/* 4-Mode Ranking Tabs + Lightweight Filters */}
        <div className="lb-header-bar">
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <div className="lb-tabs" role="tablist" aria-label="排序维度">
              {RANK_MODES.map((m) => (
                <button
                  key={m.key}
                  type="button"
                  role="tab"
                  aria-selected={rankMode === m.key}
                  className={`lb-tab ${rankMode === m.key ? 'active' : ''}`}
                  onClick={() => setRankMode(m.key)}
                >
                  {m.label}
                </button>
              ))}
            </div>
            <span style={{ fontSize: 12, color: 'var(--muted)' }}>{activeRankMeta.hint}</span>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            {scopeMode === 'all_best' && (
              <select
                value={instFilter}
                onChange={(e) => setInstFilter(e.target.value as 'all' | InstrumentCode)}
                style={{ width: 105 }}
              >
                <option value="all">全部标的</option>
                <option value="XAU">XAU</option>
                <option value="GC">GC</option>
                <option value="AU">AU</option>
              </select>
            )}
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 12, cursor: 'pointer', flexDirection: 'row' }}>
              <input
                type="checkbox"
                checked={onlyPositive}
                onChange={(e) => setOnlyPositive(e.target.checked)}
                style={{ width: 'auto' }}
              />
              <span>仅看正收益</span>
            </label>
            <button type="button" className="btn" onClick={() => void refreshLeaderboard()}>
              刷新
            </button>
          </div>
        </div>

        {/* Collapsible New Arena Panel */}
        {showArenaPanel && (
          <div
            style={{
              display: 'flex',
              flexDirection: 'column',
              gap: 10,
              padding: 12,
              borderRadius: 10,
              background: 'var(--surface-alt)',
              border: '1px solid var(--border)',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
              <strong style={{ fontSize: 13 }}>同口径全策略打擂配置（每个策略自动保留最优周期与参数）</strong>
              {arenaDetail && (
                <span className="badge">
                  最近状态: {arenaDetail.status} · {arenaDetail.progress_done}/{arenaDetail.progress_total}
                  {arenaDetail.error_message ? ` · ${arenaDetail.error_message}` : ''}
                </span>
              )}
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(145px, 1fr))', gap: 8 }}>
              <label>
                <span>标的</span>
                <select value={instrument} onChange={(e) => setInstrument(e.target.value as InstrumentCode)}>
                  {instruments.map((i) => (
                    <option key={i.code} value={i.code}>
                      {i.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                <span>数据源</span>
                <select value={datasourceId} onChange={(e) => setDatasourceId(e.target.value)}>
                  {instDatasources.map((d) => (
                    <option key={d.id ?? d.name} value={d.id ?? ''}>
                      {d.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                <span>合约模式</span>
                <select
                  value={contractMode}
                  onChange={(e) => setContractMode(e.target.value as 'continuous' | 'single')}
                >
                  <option value="single">指定单合约</option>
                  <option value="continuous">动态主力连续</option>
                </select>
              </label>
              {contractMode === 'single' ? (
                <label>
                  <span>合约</span>
                  <select value={contract} onChange={(e) => setContract(e.target.value)}>
                    {contractInfos.map((c) => (
                      <option key={c.contract} value={c.contract}>
                        {c.contract}
                      </option>
                    ))}
                  </select>
                </label>
              ) : (
                <label>
                  <span>换月复权</span>
                  <select value={rollAdjust} onChange={(e) => setRollAdjust(e.target.value as RollAdjustMethod)}>
                    <option value="backward_additive">后复权价差平移</option>
                    <option value="ratio">比例复权</option>
                    <option value="raw">不复权</option>
                  </select>
                </label>
              )}
              <label>
                <span>周期模式</span>
                <select
                  value={timeframeMode}
                  onChange={(e) => setTimeframeMode(e.target.value as ArenaRequestPayload['timeframe_mode'])}
                >
                  <option value="auto">各自最优周期</option>
                  <option value="15m">统一 15m</option>
                  <option value="1h">统一 1h</option>
                  <option value="1d">统一 1d</option>
                </select>
              </label>
              <label>
                <span>开始日期</span>
                <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
              </label>
              <label>
                <span>结束日期</span>
                <input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
              </label>
              <label>
                <span>多起点稳健</span>
                <select value={multiStartCount} onChange={(e) => setMultiStartCount(Number(e.target.value))}>
                  <option value={0}>关闭（快速）</option>
                  <option value={5}>5 个起点</option>
                  <option value={6}>6 个起点</option>
                </select>
              </label>
              <label>
                <span>指标预热</span>
                <select value={warmupBars} onChange={(e) => setWarmupBars(Number(e.target.value))}>
                  <option value={0}>0 根</option>
                  <option value={250}>250 根</option>
                  <option value={500}>500 根</option>
                </select>
              </label>
              {costModel && (
                <label>
                  <span>滑点 ({costModel.slippage_mode})</span>
                  <input
                    type="number"
                    step="0.5"
                    value={costModel.slippage_value}
                    onChange={(e) =>
                      setCostModel({ ...costModel, slippage_value: Number(e.target.value) || 0 })
                    }
                  />
                </label>
              )}
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <button
                type="button"
                className="btn btn-primary"
                disabled={runningArena || !datasourceId}
                onClick={() => void handleRunArena()}
              >
                {runningArena ? '全策略打擂运行中...' : '立即开跑全策略打擂'}
              </button>
              {arenaError && <span className="neg">{arenaError}</span>}
            </div>
          </div>
        )}
      </section>

      {/* Top 3 Podium Cards */}
      {top3.length > 0 && (
        <section className="lb-podium" aria-label="前三强策略">
          {top3.map((row, idx) => {
            const medal = idx === 0 ? '🥇 第 1 名' : idx === 1 ? '🥈 第 2 名' : '🥉 第 3 名';
            const primary = formatPrimaryMetric(row, rankMode);
            const liveTf = (['1m', '5m', '15m', '30m', '1h'].includes(row.entry.timeframe)
              ? row.entry.timeframe
              : '1h') as LiveChartPreset['timeframe'];
            return (
              <div key={row.entry.entry_id} className={`lb-podium-card ${idx === 0 ? 'rank-1' : ''}`}>
                <div className="lb-podium-top">
                  <div style={{ minWidth: 0 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4 }}>
                      <strong style={{ fontSize: 12, color: 'var(--accent)' }}>{medal}</strong>
                      <span className={`lb-tier lb-tier-${row.tier}`}>{row.tier} 级</span>
                      <span className="badge">{row.entry.timeframe}</span>
                    </div>
                    <div
                      style={{
                        fontWeight: 700,
                        fontSize: 15,
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                      title={cleanStrategyTitle(row.entry)}
                    >
                      {cleanStrategyTitle(row.entry)}
                    </div>
                  </div>
                  <div style={{ textAlign: 'right', flexShrink: 0 }}>
                    <div className={`lb-podium-metric ${primary.cls}`}>{primary.value}</div>
                    <div style={{ fontSize: 11, color: 'var(--muted)' }}>{primary.label}</div>
                  </div>
                </div>

                <div className="lb-podium-stats">
                  <div>
                    <span className="lb-podium-stat-label">夏普</span>
                    <strong>{row.sharpe.toFixed(2)}</strong>
                  </div>
                  <div>
                    <span className="lb-podium-stat-label">收益/回撤</span>
                    <strong>{row.retMdd.toFixed(2)}x</strong>
                  </div>
                  <div>
                    <span className="lb-podium-stat-label">总收益</span>
                    <strong className={row.entry.metrics.total_return_pct >= 0 ? 'pos' : 'neg'}>
                      {row.entry.metrics.total_return_pct >= 0 ? '+' : ''}
                      {row.entry.metrics.total_return_pct.toFixed(1)}%
                    </strong>
                  </div>
                  <div>
                    <span className="lb-podium-stat-label">最大回撤</span>
                    <strong className="neg">{row.entry.metrics.max_drawdown_pct.toFixed(1)}%</strong>
                  </div>
                </div>

                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginTop: 2 }}>
                  <span style={{ fontSize: 11, color: 'var(--muted)' }}>
                    PF {row.pf.toFixed(2)} · 胜率 {row.entry.metrics.win_rate_pct.toFixed(1)}% · {row.entry.metrics.total_trades} 笔
                  </span>
                  <div style={{ display: 'flex', gap: 6 }}>
                    {row.entry.instrument === 'XAU' && (
                      <button
                        type="button"
                        className="btn btn-primary"
                        style={{ padding: '4px 10px', fontSize: 12 }}
                        onClick={() =>
                          onApplyToLive({
                            strategy_id: row.entry.strategy_id,
                            timeframe: liveTf,
                            params: row.entry.params,
                          })
                        }
                      >
                        去盯盘
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn"
                      style={{ padding: '4px 10px', fontSize: 12 }}
                      onClick={() =>
                        onApplyToWorkbench({
                          strategy_id: row.entry.strategy_id,
                          instrument: row.entry.instrument,
                          datasource_id: row.entry.datasource_id,
                          contract_mode: row.entry.contract_mode,
                          contract: row.entry.contract ?? null,
                          roll_adjust: row.entry.roll_adjust,
                          timeframe: (['1m', '5m', '15m', '1h', '1d'].includes(row.entry.timeframe)
                            ? row.entry.timeframe
                            : '1h') as WorkbenchPreset['timeframe'],
                          start_date: row.entry.start_time.slice(0, 10),
                          end_date: row.entry.end_time.slice(0, 10),
                          params: row.entry.params,
                          cost: row.entry.cost,
                        })
                      }
                    >
                      工作台
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </section>
      )}

      {/* Main Clean 1-Strategy-1-Row Table */}
      <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div tabIndex={0} role="region" aria-label="全策略实力排行榜" className="table-wrapper" style={{ maxBlockSize: 'min(680px, 74vh)' }}>
          <table>
            <thead>
              <tr>
                <th style={{ width: 52 }}>排名</th>
                <th>梯队 &amp; 策略</th>
                <th>最优周期</th>
                <th className={rankMode === 'composite' ? 'lb-col-active' : ''}>综合分</th>
                <th className={rankMode === 'sharpe' ? 'lb-col-active' : ''}>夏普</th>
                <th className={rankMode === 'ret_mdd' ? 'lb-col-active' : ''}>收益回撤比</th>
                <th className={rankMode === 'return' ? 'lb-col-active' : ''}>总收益率</th>
                <th>最大回撤</th>
                <th>盈亏比 PF</th>
                <th>胜率 / 笔数</th>
                <th>最优参数组合</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {scoredRows.length > 0 ? (
                scoredRows.map((row, idx) => {
                  const e = row.entry;
                  const medal = idx === 0 ? '🥇 1' : idx === 1 ? '🥈 2' : idx === 2 ? '🥉 3' : String(idx + 1);
                  const liveTf = (['1m', '5m', '15m', '30m', '1h'].includes(e.timeframe)
                    ? e.timeframe
                    : '1h') as LiveChartPreset['timeframe'];
                  const paramEntries = Object.entries(e.params);
                  const isExpanded = Boolean(expandedParams[e.entry_id]);
                  const visibleParams = isExpanded ? paramEntries : paramEntries.slice(0, 3);
                  const hiddenCount = Math.max(0, paramEntries.length - visibleParams.length);

                  return (
                    <tr key={e.entry_id}>
                      <td>
                        <strong>{medal}</strong>
                      </td>
                      <td>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                          <span className={`lb-tier lb-tier-${row.tier}`}>{row.tier}</span>
                          <div>
                            <div style={{ fontWeight: 700 }}>{cleanStrategyTitle(e)}</div>
                            <div style={{ fontSize: 11, color: 'var(--muted)' }}>
                              {scopeMode === 'all_best'
                                ? `${SOURCE_LABELS[e.source_type]} · ${e.instrument} · ${e.start_time.slice(0, 10)}~${e.end_time.slice(0, 10)}${row.variantCount > 1 ? ` · 共${row.variantCount}组取最优` : ''}`
                                : e.label !== cleanStrategyTitle(e) && !e.label.includes('(默认参数)')
                                  ? e.label
                                  : `${e.start_time.slice(0, 10)} ~ ${e.end_time.slice(0, 10)}`}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td>
                        <span className="badge">{e.timeframe}</span>
                      </td>
                      <td className={rankMode === 'composite' ? 'lb-col-active' : ''}>
                        <div className="lb-score-bar-wrap">
                          <strong>{row.compositeScore.toFixed(1)}</strong>
                          <span className="lb-score-bar">
                            <span
                              className="lb-score-fill"
                              style={{ width: `${Math.max(4, Math.min(100, row.compositeScore))}%` }}
                            />
                          </span>
                        </div>
                      </td>
                      <td className={rankMode === 'sharpe' ? 'lb-col-active' : ''}>
                        <strong className={row.sharpe >= 0 ? '' : 'neg'}>
                          {e.metrics.sharpe_ratio !== null && e.metrics.sharpe_ratio !== undefined
                            ? e.metrics.sharpe_ratio.toFixed(3)
                            : '--'}
                        </strong>
                      </td>
                      <td className={rankMode === 'ret_mdd' ? 'lb-col-active' : ''}>
                        <strong className={row.retMdd >= 0 ? '' : 'neg'}>{row.retMdd.toFixed(2)}x</strong>
                      </td>
                      <td
                        className={`${e.metrics.total_return_pct >= 0 ? 'pos' : 'neg'} ${rankMode === 'return' ? 'lb-col-active' : ''}`}
                      >
                        <strong>
                          {e.metrics.total_return_pct >= 0 ? '+' : ''}
                          {e.metrics.total_return_pct.toFixed(2)}%
                        </strong>
                      </td>
                      <td className="neg">{e.metrics.max_drawdown_pct.toFixed(2)}%</td>
                      <td>{e.metrics.profit_factor !== null && e.metrics.profit_factor !== undefined ? e.metrics.profit_factor.toFixed(2) : '--'}</td>
                      <td>
                        {e.metrics.win_rate_pct.toFixed(1)}% / {e.metrics.total_trades}
                      </td>
                      <td style={{ maxWidth: 260, whiteSpace: 'normal' }}>
                        {paramEntries.length > 0 ? (
                          <div>
                            {visibleParams.map(([k, v]) => (
                              <span key={k} className="lb-param-pill">
                                {k}={String(v)}
                              </span>
                            ))}
                            {hiddenCount > 0 && (
                              <button
                                type="button"
                                className="lb-param-toggle"
                                onClick={() =>
                                  setExpandedParams((prev) => ({ ...prev, [e.entry_id]: true }))
                                }
                              >
                                +{hiddenCount}项
                              </button>
                            )}
                            {isExpanded && paramEntries.length > 3 && (
                              <button
                                type="button"
                                className="lb-param-toggle"
                                onClick={() =>
                                  setExpandedParams((prev) => ({ ...prev, [e.entry_id]: false }))
                                }
                              >
                                收起
                              </button>
                            )}
                          </div>
                        ) : (
                          <span style={{ color: 'var(--muted)' }}>默认</span>
                        )}
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: 6 }}>
                          {e.instrument === 'XAU' && (
                            <button
                              type="button"
                              className="btn btn-primary"
                              style={{ padding: '4px 9px', fontSize: 12 }}
                              onClick={() =>
                                onApplyToLive({
                                  strategy_id: e.strategy_id,
                                  timeframe: liveTf,
                                  params: e.params,
                                })
                              }
                            >
                              盯盘
                            </button>
                          )}
                          <button
                            type="button"
                            className="btn"
                            style={{ padding: '4px 9px', fontSize: 12 }}
                            onClick={() =>
                              onApplyToWorkbench({
                                strategy_id: e.strategy_id,
                                instrument: e.instrument,
                                datasource_id: e.datasource_id,
                                contract_mode: e.contract_mode,
                                contract: e.contract ?? null,
                                roll_adjust: e.roll_adjust,
                                timeframe: (['1m', '5m', '15m', '1h', '1d'].includes(e.timeframe)
                                  ? e.timeframe
                                  : '1h') as WorkbenchPreset['timeframe'],
                                start_date: e.start_time.slice(0, 10),
                                end_date: e.end_time.slice(0, 10),
                                params: e.params,
                                cost: e.cost,
                              })
                            }
                          >
                            工作台
                          </button>
                          {e.run_id && (
                            <button
                              type="button"
                              className="btn"
                              style={{ padding: '4px 9px', fontSize: 12 }}
                              onClick={() => onOpenReport(e.run_id!)}
                            >
                              报告
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })
              ) : (
                <tr>
                  <td colSpan={12} style={{ color: 'var(--muted)', padding: '24px 12px', textAlign: 'center' }}>
                    暂无符合条件的榜单记录，可点击右上角「发起新一轮打擂」或切换到「全库历史最优」。
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
