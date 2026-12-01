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

type SortKey =
  | 'sharpe'
  | 'return'
  | 'calmar'
  | 'drawdown'
  | 'profit_factor'
  | 'win_rate'
  | 'multi_start_mean';

const SOURCE_LABELS: Record<LeaderboardEntry['source_type'], string> = {
  arena: '打擂横评',
  sweep: '寻优Top',
  backtest: '单次回测',
};

function formatParams(params: Record<string, number | boolean | string>): string {
  const parts = Object.entries(params).map(([k, v]) => `${k}=${String(v)}`);
  return parts.length > 0 ? parts.join(', ') : '--';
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

  const [instrument, setInstrument] = useState<InstrumentCode>('XAU');
  const [datasourceId, setDatasourceId] = useState<string>('');
  const [contractMode, setContractMode] = useState<'continuous' | 'single'>('single');
  const [contract, setContract] = useState<string>('XAUUSD.OTC');
  const [contractInfos, setContractInfos] = useState<DataSourcePreview['contracts']>([]);
  const [rollAdjust, setRollAdjust] = useState<RollAdjustMethod>('backward_additive');
  const [timeframeMode, setTimeframeMode] = useState<ArenaRequestPayload['timeframe_mode']>('auto');
  const [startDate, setStartDate] = useState<string>('2026-09-22');
  const [endDate, setEndDate] = useState<string>(() => new Date().toISOString().slice(0, 10));
  const [multiStartCount, setMultiStartCount] = useState<number>(6);
  const [warmupBars, setWarmupBars] = useState<number>(250);
  const [costModel, setCostModel] = useState<TradingCostModel | null>(null);
  const [arenaError, setArenaError] = useState<string>('');

  const [sourceFilter, setSourceFilter] = useState<'all' | 'arena' | 'sweep' | 'backtest'>('all');
  const [instFilter, setInstFilter] = useState<'all' | InstrumentCode>('all');
  const [minTradesFilter, setMinTradesFilter] = useState<number>(10);
  const [sortBy, setSortBy] = useState<SortKey>('sharpe');

  async function refreshLeaderboard() {
    setEntries(await api.getLeaderboard());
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
        // Default to realistic 100 oz MT5 standard lot + 1.5 bps/side slippage.
        setCostModel({
          initial_capital: 100000,
          margin_mode: 'rate',
          margin_rate: 0.02,
          fixed_margin: 0,
          contract_size: 100,
          commission_mode: 'ratio',
          commission_value: 0,
          slippage_mode: 'bps',
          slippage_value: 1.5,
        });
      } else if (instrument === 'GC') {
        setCostModel({ ...instSpec.default_cost, margin_mode: 'fixed_per_lot', fixed_margin: 20000 });
      } else {
        setCostModel({ ...instSpec.default_cost });
      }
    }
    const instSources = datasources.filter((d) => d.instrument === instrument);
    const preferred = instSources.find((d) => d.source_timeframe === '1m') ?? instSources[0];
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
    } catch (err) {
      setArenaError(String(err));
    }
  }

  const rankedRows = useMemo(() => {
    const filtered = entries.filter((e) => {
      if (sourceFilter !== 'all' && e.source_type !== sourceFilter) return false;
      if (instFilter !== 'all' && e.instrument !== instFilter) return false;
      if (e.metrics.total_trades < minTradesFilter) return false;
      return true;
    });
    return [...filtered].sort((a, b) => {
      switch (sortBy) {
        case 'return':
          return b.metrics.total_return_pct - a.metrics.total_return_pct;
        case 'calmar':
          return (b.metrics.calmar_ratio ?? -1e9) - (a.metrics.calmar_ratio ?? -1e9);
        case 'drawdown':
          return a.metrics.max_drawdown_pct - b.metrics.max_drawdown_pct;
        case 'profit_factor':
          return (b.metrics.profit_factor ?? -1e9) - (a.metrics.profit_factor ?? -1e9);
        case 'win_rate':
          return b.metrics.win_rate_pct - a.metrics.win_rate_pct;
        case 'multi_start_mean':
          return (b.multi_start?.mean_return_pct ?? -1e9) - (a.multi_start?.mean_return_pct ?? -1e9);
        case 'sharpe':
        default:
          return (
            (b.metrics.sharpe_ratio ?? -1e9) - (a.metrics.sharpe_ratio ?? -1e9) ||
            b.metrics.total_return_pct - a.metrics.total_return_pct
          );
      }
    });
  }, [entries, sourceFilter, instFilter, minTradesFilter, sortBy]);

  const instDatasources = datasources.filter((d) => d.instrument === instrument);
  const runningArena = arenaDetail?.status === 'pending' || arenaDetail?.status === 'running';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <div>
            <strong style={{ fontSize: 16 }}>全策略打擂横评（同一数据 + 同一成本口径）</strong>
            <span style={{ marginLeft: 10, fontSize: 12, color: 'var(--muted)' }}>
              自动对比全部内置策略、调优预设及自研草稿，一键找出当前行情最强策略与参数
            </span>
          </div>
          {arenaDetail && (
            <span className="badge">
              最近打擂: {arenaDetail.status} · 进度 {arenaDetail.progress_done} / {arenaDetail.progress_total}
              {arenaDetail.error_message ? ` · ${arenaDetail.error_message}` : ''}
            </span>
          )}
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 8 }}>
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
            <span>打擂周期</span>
            <select
              value={timeframeMode}
              onChange={(e) => setTimeframeMode(e.target.value as ArenaRequestPayload['timeframe_mode'])}
            >
              <option value="auto">各自默认周期 (15m/1h)</option>
              <option value="5m">统一 5m</option>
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
            <span>多起点稳健检验</span>
            <select value={multiStartCount} onChange={(e) => setMultiStartCount(Number(e.target.value))}>
              <option value={0}>关闭（快速）</option>
              <option value={5}>5 个不同起点</option>
              <option value={6}>6 个不同起点</option>
              <option value={10}>10 个不同起点</option>
            </select>
          </label>
          <label>
            <span>指标预热</span>
            <select value={warmupBars} onChange={(e) => setWarmupBars(Number(e.target.value))}>
              <option value={0}>0（无预热）</option>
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
            {runningArena ? '全策略打擂运行中...' : '一键横评全策略排行'}
          </button>
          <button type="button" className="btn" onClick={() => void refreshLeaderboard()}>
            刷新榜单
          </button>
          {costModel && (
            <span style={{ fontSize: 12, color: 'var(--muted)' }}>
              当前口径：初始资金 {costModel.initial_capital.toLocaleString()} · 合约乘数 {costModel.contract_size} · 滑点{' '}
              {costModel.slippage_value} {costModel.slippage_mode}
            </span>
          )}
          {arenaError && <span className="neg">{arenaError}</span>}
        </div>
      </section>

      <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <strong>策略与参数综合排行榜（共 {rankedRows.length} 条记录）</strong>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
            <select
              value={sourceFilter}
              onChange={(e) => setSourceFilter(e.target.value as 'all' | 'arena' | 'sweep' | 'backtest')}
              style={{ width: 130 }}
            >
              <option value="all">全部来源</option>
              <option value="arena">打擂横评</option>
              <option value="sweep">参数寻优Top</option>
              <option value="backtest">单次回测</option>
            </select>
            <select
              value={instFilter}
              onChange={(e) => setInstFilter(e.target.value as 'all' | InstrumentCode)}
              style={{ width: 110 }}
            >
              <option value="all">全部标的</option>
              <option value="XAU">XAU</option>
              <option value="GC">GC</option>
              <option value="AU">AU</option>
            </select>
            <select
              value={minTradesFilter}
              onChange={(e) => setMinTradesFilter(Number(e.target.value))}
              style={{ width: 135 }}
            >
              <option value={0}>不限交易笔数</option>
              <option value={5}>至少 5 笔交易</option>
              <option value={10}>至少 10 笔交易</option>
              <option value={20}>至少 20 笔交易</option>
            </select>
            <select value={sortBy} onChange={(e) => setSortBy(e.target.value as SortKey)} style={{ width: 150 }}>
              <option value="sharpe">按夏普比率排序</option>
              <option value="return">按总收益率排序</option>
              <option value="calmar">按卡玛比率排序</option>
              <option value="drawdown">按最小回撤排序</option>
              <option value="profit_factor">按盈亏比排序</option>
              <option value="win_rate">按胜率排序</option>
              <option value="multi_start_mean">按多起点均值排序</option>
            </select>
          </div>
        </div>

        <div tabIndex={0} role="region" aria-label="策略与参数排行榜" className="table-wrapper" style={{ maxBlockSize: 'min(620px, 70vh)' }}>
          <table>
            <thead>
              <tr>
                <th>#</th>
                <th>来源</th>
                <th>策略与标签</th>
                <th>标的 / 周期</th>
                <th>总收益率</th>
                <th>最大回撤</th>
                <th>夏普</th>
                <th>盈亏比</th>
                <th>胜率 / 笔数</th>
                <th>多起点 (胜率 / 均值 / 最差)</th>
                <th>关键参数组合</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {rankedRows.length > 0 ? (
                rankedRows.map((row, idx) => {
                  const medal = idx === 0 ? '🥇 1' : idx === 1 ? '🥈 2' : idx === 2 ? '🥉 3' : String(idx + 1);
                  const liveTf = (['1m', '5m', '15m', '1h'].includes(row.timeframe)
                    ? row.timeframe
                    : '15m') as LiveChartPreset['timeframe'];
                  return (
                    <tr key={row.entry_id}>
                      <td>
                        <strong>{medal}</strong>
                      </td>
                      <td>
                        <span className="badge">{SOURCE_LABELS[row.source_type]}</span>
                      </td>
                      <td>
                        <strong>{row.label}</strong>
                        <div style={{ fontSize: 11, color: 'var(--muted)' }}>
                          {row.start_time.slice(0, 10)} ~ {row.end_time.slice(0, 10)}
                        </div>
                      </td>
                      <td>
                        {row.instrument}
                        {row.contract ? ` (${row.contract})` : ''} · {row.timeframe}
                      </td>
                      <td className={row.metrics.total_return_pct >= 0 ? 'pos' : 'neg'}>
                        <strong>{row.metrics.total_return_pct.toFixed(2)}%</strong>
                      </td>
                      <td className="neg">{row.metrics.max_drawdown_pct.toFixed(2)}%</td>
                      <td>{row.metrics.sharpe_ratio?.toFixed(2) ?? '--'}</td>
                      <td>{row.metrics.profit_factor?.toFixed(2) ?? '--'}</td>
                      <td>
                        {row.metrics.win_rate_pct.toFixed(1)}% / {row.metrics.total_trades}
                      </td>
                      <td>
                        {row.multi_start ? (
                          <span>
                            {row.multi_start.positive_count}/{row.multi_start.start_count} ·{' '}
                            <span className={row.multi_start.mean_return_pct >= 0 ? 'pos' : 'neg'}>
                              {row.multi_start.mean_return_pct.toFixed(1)}%
                            </span>{' '}
                            /{' '}
                            <span className={row.multi_start.min_return_pct >= 0 ? 'pos' : 'neg'}>
                              {row.multi_start.min_return_pct.toFixed(1)}%
                            </span>
                          </span>
                        ) : (
                          '--'
                        )}
                      </td>
                      <td style={{ maxWidth: 280, whiteSpace: 'normal', fontSize: 12 }}>
                        {formatParams(row.params)}
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: 6 }}>
                          {row.instrument === 'XAU' && (
                            <button
                              type="button"
                              className="btn btn-primary"
                              onClick={() =>
                                onApplyToLive({
                                  strategy_id: row.strategy_id,
                                  timeframe: liveTf,
                                  params: row.params,
                                })
                              }
                            >
                              去盯盘
                            </button>
                          )}
                          <button
                            type="button"
                            className="btn"
                            onClick={() =>
                              onApplyToWorkbench({
                                strategy_id: row.strategy_id,
                                instrument: row.instrument,
                                datasource_id: row.datasource_id,
                                contract_mode: row.contract_mode,
                                contract: row.contract ?? null,
                                roll_adjust: row.roll_adjust,
                                timeframe: (['1m', '5m', '15m', '1h', '1d'].includes(row.timeframe)
                                  ? row.timeframe
                                  : '15m') as WorkbenchPreset['timeframe'],
                                start_date: row.start_time.slice(0, 10),
                                end_date: row.end_time.slice(0, 10),
                                params: row.params,
                                cost: row.cost,
                              })
                            }
                          >
                            回工作台
                          </button>
                          {row.run_id && (
                            <button type="button" className="btn" onClick={() => onOpenReport(row.run_id!)}>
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
                  <td colSpan={12} style={{ color: 'var(--muted)' }}>
                    暂无符合筛选条件的记录，可点击上方“一键横评全策略排行”或先运行回测/寻优。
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
