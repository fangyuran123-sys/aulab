import { useEffect, useMemo, useRef, useState } from 'react';
import { echarts } from '../lib/echarts';
import { api } from '../api/client';
import type {
  DataSourceMapping,
  DataSourcePreview,
  InstrumentCode,
  InstrumentSpec,
  ParamAxisSpec,
  RollAdjustMethod,
  StrategySummary,
  SweepMethod,
  SweepObjective,
  SweepRequestPayload,
  SweepRunDetail,
  SweepRunSummary,
  SweepTrialAiAudit,
  TradingCostModel,
} from '../api/types';

export interface WorkbenchPreset {
  strategy_id: string;
  instrument: InstrumentCode;
  datasource_id: string;
  contract_mode: 'continuous' | 'single';
  contract: string | null;
  roll_adjust: RollAdjustMethod;
  timeframe: '1m' | '5m' | '15m' | '1h' | '1d';
  start_date: string;
  end_date: string;
  params: Record<string, number | boolean | string>;
  cost: TradingCostModel;
}

interface Props {
  instruments: InstrumentSpec[];
  datasources: DataSourceMapping[];
  strategies: StrategySummary[];
  isDark: boolean;
  onApplyToWorkbench: (preset: WorkbenchPreset) => void;
}

const TIMEFRAME_ORDER: Record<SweepRequestPayload['timeframe'], number> = {
  '1m': 1,
  '5m': 5,
  '15m': 15,
  '1h': 60,
  '1d': 1440,
};

function countAxisValues(axis: ParamAxisSpec): number {
  if (axis.mode === 'fixed') return 1;
  if (axis.mode === 'values') return Math.max(1, axis.values?.length ?? 1);
  if (
    axis.start === undefined ||
    axis.start === null ||
    axis.stop === undefined ||
    axis.stop === null ||
    !axis.step ||
    axis.step <= 0 ||
    axis.stop < axis.start
  ) {
    return 0;
  }
  return Math.min(200, Math.floor((axis.stop - axis.start + 1e-9) / axis.step) + 1);
}

export function SweepView({
  instruments,
  datasources,
  strategies,
  isDark,
  onApplyToWorkbench,
}: Props) {
  const [strategyId, setStrategyId] = useState<string>(strategies[0]?.id ?? '');
  const selectedStrategy = strategies.find((s) => s.id === strategyId) ?? strategies[0];

  const [instrument, setInstrument] = useState<InstrumentCode>('GC');
  const [datasourceId, setDatasourceId] = useState<string>('');
  const [contractMode, setContractMode] = useState<'continuous' | 'single'>('single');
  const [contract, setContract] = useState<string>('GC2612.COMEX');
  const [contractInfos, setContractInfos] = useState<DataSourcePreview['contracts']>([]);
  const [rollAdjust, setRollAdjust] = useState<RollAdjustMethod>('backward_additive');
  const [timeframe, setTimeframe] = useState<SweepRequestPayload['timeframe']>('1h');
  const [startDate, setStartDate] = useState('2026-09-02');
  const [endDate, setEndDate] = useState('2026-11-26');
  const [costModel, setCostModel] = useState<TradingCostModel | null>(null);

  const [axes, setAxes] = useState<ParamAxisSpec[]>([]);
  const [method, setMethod] = useState<SweepMethod>('grid');
  const [maxTrials, setMaxTrials] = useState<number>(150);
  const [objective, setObjective] = useState<SweepObjective>('sharpe_ratio');
  const [minTrades, setMinTrades] = useState<number>(10);
  const [oosRatio, setOosRatio] = useState<number>(0.3);
  const [multiStartCount, setMultiStartCount] = useState<number>(5);
  const [warmupBars, setWarmupBars] = useState<number>(250);
  const [walkForwardFolds, setWalkForwardFolds] = useState<number>(0);
  const [closeOnEnd, setCloseOnEnd] = useState<boolean>(true);
  const [selectedTrialIdx, setSelectedTrialIdx] = useState<number | null>(null);

  const [activeSweepId, setActiveSweepId] = useState<string | null>(null);
  const [sweepDetail, setSweepDetail] = useState<SweepRunDetail | null>(null);
  const [history, setHistory] = useState<SweepRunSummary[]>([]);
  const [error, setError] = useState<string>('');

  const [heatX, setHeatX] = useState<string>('');
  const [heatY, setHeatY] = useState<string>('');
  const heatmapRef = useRef<HTMLDivElement | null>(null);

  const [aiAudits, setAiAudits] = useState<Record<number, SweepTrialAiAudit>>({});
  const [aiAuditModel, setAiAuditModel] = useState<string>('');
  const [aiAuditLoading, setAiAuditLoading] = useState(false);
  const [aiAuditError, setAiAuditError] = useState<string>('');

  useEffect(() => {
    if (!strategyId && strategies.length > 0) {
      setStrategyId(strategies[0].id);
    }
  }, [strategies, strategyId]);

  useEffect(() => {
    if (!selectedStrategy) return;
    const nextAxes: ParamAxisSpec[] = selectedStrategy.params.map((p) => {
      const defNum = typeof p.default === 'number' ? p.default : 1;
      const step = p.step ?? 1;
      return {
        name: p.name,
        mode: 'fixed',
        value: p.default,
        start: Math.max(p.min ?? 0, defNum - step * 2),
        stop: Math.min(p.max ?? defNum + step * 2, defNum + step * 2),
        step,
      };
    });
    setAxes(nextAxes);
  }, [selectedStrategy?.id]);

  useEffect(() => {
    const instSpec = instruments.find((i) => i.code === instrument);
    if (instSpec) {
      setCostModel(
        instrument === 'GC'
          ? { ...instSpec.default_cost, margin_mode: 'fixed_per_lot', fixed_margin: 20000 }
          : { ...instSpec.default_cost },
      );
    }
    const instSources = datasources.filter((d) => d.instrument === instrument);
    const preferred = instSources.find((d) => d.source_timeframe === '1h') ?? instSources[0];
    if (preferred?.id) {
      setDatasourceId(preferred.id);
    }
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

  async function refreshHistory() {
    setHistory(await api.listSweeps());
  }

  useEffect(() => {
    void refreshHistory();
  }, []);

  useEffect(() => {
    if (!activeSweepId) return;
    let stopped = false;
    const poll = async () => {
      try {
        const d = await api.getSweep(activeSweepId);
        if (stopped) return;
        setSweepDetail(d);
        if (['succeeded', 'failed', 'cancelled'].includes(d.status)) {
          stopped = true;
          void refreshHistory();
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
  }, [activeSweepId]);

  useEffect(() => {
    setAiAudits({});
    setAiAuditModel('');
    setAiAuditError('');
  }, [activeSweepId]);

  const scannedAxes = useMemo(() => axes.filter((a) => a.mode !== 'fixed'), [axes]);
  const activeHeatmapAxes = useMemo(() => {
    const detailAxes = sweepDetail?.config?.axes?.filter((a) => a.mode !== 'fixed');
    if (detailAxes && detailAxes.length >= 2) return detailAxes;
    return scannedAxes;
  }, [sweepDetail?.config?.axes, scannedAxes]);
  const estimatedCombos = useMemo(
    () => axes.reduce((acc, a) => acc * countAxisValues(a), 1),
    [axes],
  );

  useEffect(() => {
    if (activeHeatmapAxes.length >= 2) {
      const nextX = activeHeatmapAxes.some((a) => a.name === heatX)
        ? heatX
        : activeHeatmapAxes[0].name;
      const nextY =
        activeHeatmapAxes.some((a) => a.name === heatY) && heatY !== nextX
          ? heatY
          : (activeHeatmapAxes.find((a) => a.name !== nextX)?.name ?? activeHeatmapAxes[1].name);
      if (nextX !== heatX) setHeatX(nextX);
      if (nextY !== heatY) setHeatY(nextY);
    } else {
      if (heatX) setHeatX('');
      if (heatY) setHeatY('');
    }
  }, [activeHeatmapAxes, heatX, heatY]);

  useEffect(() => {
    const container = heatmapRef.current;
    const trials = sweepDetail?.result?.trials;
    if (!container || !trials || trials.length === 0 || !heatX || !heatY || heatX === heatY) return;

    const xVals = Array.from(new Set(trials.map((t) => String(t.params[heatX] ?? '')))).sort(
      (a, b) => Number(a) - Number(b),
    );
    const yVals = Array.from(new Set(trials.map((t) => String(t.params[heatY] ?? '')))).sort(
      (a, b) => Number(a) - Number(b),
    );

    const bestCell = new Map<string, number>();
    for (const t of trials) {
      const key = `${String(t.params[heatX])}::${String(t.params[heatY])}`;
      const val = t.passed_min_trades ? t.score : -999999;
      const cur = bestCell.get(key);
      if (cur === undefined || val > cur) bestCell.set(key, val);
    }

    const dataPoints: Array<[number, number, number]> = [];
    let minV = Infinity;
    let maxV = -Infinity;
    xVals.forEach((xv, xi) => {
      yVals.forEach((yv, yi) => {
        const v = bestCell.get(`${xv}::${yv}`);
        if (v !== undefined && v > -99999) {
          minV = Math.min(minV, v);
          maxV = Math.max(maxV, v);
          dataPoints.push([xi, yi, Number(v.toFixed(3))]);
        }
      });
    });

    const chart = echarts.init(container, isDark ? 'dark' : undefined);
    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: {
        position: 'top',
        formatter: (params: { value: [number, number, number] }) => {
          const [xi, yi, v] = params.value;
          return `${heatX}=${xVals[xi]}, ${heatY}=${yVals[yi]}<br/>目标得分: ${v}`;
        },
      },
      grid: { left: 70, right: 40, top: 24, bottom: 50 },
      xAxis: { type: 'category', name: heatX, data: xVals },
      yAxis: { type: 'category', name: heatY, data: yVals },
      visualMap: {
        min: Number.isFinite(minV) ? minV : 0,
        max: Number.isFinite(maxV) && maxV > minV ? maxV : 1,
        calculable: true,
        orient: 'horizontal',
        left: 'center',
        bottom: 0,
      },
      series: [
        {
          type: 'heatmap',
          data: dataPoints,
          label: { show: dataPoints.length <= 64 },
        },
      ],
    });
    const onResize = () => chart.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.dispose();
    };
  }, [sweepDetail, heatX, heatY, isDark]);

  const currentDs = datasources.find((d) => d.id === datasourceId);
  const sourceMinMinutes =
    TIMEFRAME_ORDER[(currentDs?.source_timeframe as SweepRequestPayload['timeframe']) ?? '1m'] ?? 1;

  async function handleStartSweep() {
    if (!selectedStrategy || !datasourceId) return;
    setError('');
    try {
      const payload: SweepRequestPayload = {
        strategy_id: selectedStrategy.id,
        instrument,
        datasource_id: datasourceId,
        contract_mode: contractMode,
        contract: contractMode === 'single' && contract ? contract : null,
        roll_adjust: rollAdjust,
        timeframe,
        start_time: `${startDate}T00:00:00Z`,
        end_time: `${endDate}T23:59:59Z`,
        axes,
        method,
        max_trials: maxTrials,
        objective,
        min_trades: minTrades,
        oos_ratio: oosRatio,
        top_oos_count: 5,
        multi_start_count: multiStartCount,
        warmup_bars: warmupBars,
        walk_forward_folds: walkForwardFolds,
        cost_override: costModel,
        close_on_end: closeOnEnd,
      };
      setSelectedTrialIdx(null);
      setAiAudits({});
      setAiAuditModel('');
      setAiAuditError('');
      const res = await api.submitSweep(payload);
      setActiveSweepId(res.sweep_id);
    } catch (err) {
      setError(String(err));
    }
  }

  async function handleCancelSweep() {
    if (!activeSweepId) return;
    await api.cancelSweep(activeSweepId);
  }

  async function handleAiAudit() {
    if (!sweepDetail?.id) return;
    setAiAuditLoading(true);
    setAiAuditError('');
    try {
      const res = await api.auditSweepAi(sweepDetail.id, 3);
      const map: Record<number, SweepTrialAiAudit> = {};
      for (const item of res.audits) {
        map[item.trial_index] = item;
      }
      setAiAudits(map);
      setAiAuditModel(res.model);
    } catch (err) {
      setAiAuditError(String(err));
    } finally {
      setAiAuditLoading(false);
    }
  }

  const instDatasources = datasources.filter((d) => d.instrument === instrument);
  const activeCurrency = instruments.find((i) => i.code === instrument)?.currency ?? 'USD';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 1fr', gap: 14, alignItems: 'start' }}>
        <section className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
            <strong>1. 参数空间配置（基于 ParamSpec）</strong>
            <span className="badge">
              预估组合数: {estimatedCombos} {method === 'grid' ? `/ 上限 ${maxTrials}` : `(随机抽 ${Math.min(maxTrials, estimatedCombos)} 组)`}
            </span>
          </div>

          <label style={{ display: 'block', marginBottom: 10 }}>
            <span>目标策略</span>
            <select value={strategyId} onChange={(e) => setStrategyId(e.target.value)}>
              {strategies.map((s) => (
                <option key={s.id} value={s.id}>
                  [{s.category}] {s.name}
                </option>
              ))}
            </select>
          </label>

          <div tabIndex={0} role="region" aria-label="参数扫描表" className="table-wrapper">
            <table>
              <thead>
                <tr>
                  <th>参数</th>
                  <th>模式</th>
                  <th>固定值 / 起始</th>
                  <th>结束</th>
                  <th>步长</th>
                </tr>
              </thead>
              <tbody>
                {axes.map((ax, idx) => {
                  const spec = selectedStrategy?.params.find((p) => p.name === ax.name);
                  const isNumeric = spec?.type === 'int' || spec?.type === 'float';
                  return (
                    <tr key={ax.name}>
                      <td>{spec?.label ?? ax.name}</td>
                      <td>
                        <select
                          value={ax.mode}
                          disabled={!isNumeric}
                          onChange={(e) => {
                            const next = [...axes];
                            next[idx] = { ...ax, mode: e.target.value as 'fixed' | 'range' };
                            setAxes(next);
                          }}
                        >
                          <option value="fixed">固定</option>
                          {isNumeric && <option value="range">范围扫描</option>}
                        </select>
                      </td>
                      {ax.mode === 'fixed' ? (
                        <>
                          <td>
                            <input
                              type={isNumeric ? 'number' : 'text'}
                              step={spec?.step ?? undefined}
                              value={String(ax.value ?? spec?.default ?? '')}
                              onChange={(e) => {
                                const next = [...axes];
                                const val =
                                  spec?.type === 'int'
                                    ? Number.parseInt(e.target.value, 10) || 0
                                    : spec?.type === 'float'
                                      ? Number.parseFloat(e.target.value) || 0
                                      : e.target.value;
                                next[idx] = { ...ax, value: val };
                                setAxes(next);
                              }}
                            />
                          </td>
                          <td>--</td>
                          <td>--</td>
                        </>
                      ) : (
                        <>
                          <td>
                            <input
                              type="number"
                              step={spec?.step ?? undefined}
                              value={ax.start ?? 0}
                              onChange={(e) => {
                                const next = [...axes];
                                next[idx] = { ...ax, start: Number(e.target.value) };
                                setAxes(next);
                              }}
                            />
                          </td>
                          <td>
                            <input
                              type="number"
                              step={spec?.step ?? undefined}
                              value={ax.stop ?? 0}
                              onChange={(e) => {
                                const next = [...axes];
                                next[idx] = { ...ax, stop: Number(e.target.value) };
                                setAxes(next);
                              }}
                            />
                          </td>
                          <td>
                            <input
                              type="number"
                              step={spec?.step ?? undefined}
                              value={ax.step ?? 1}
                              onChange={(e) => {
                                const next = [...axes];
                                next[idx] = { ...ax, step: Number(e.target.value) || 1 };
                                setAxes(next);
                              }}
                            />
                          </td>
                        </>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>

        <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <strong>2. 标的、防过拟合与成本配置</strong>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
            <label>
              <span>标的 ({activeCurrency})</span>
              <select value={instrument} onChange={(e) => setInstrument(e.target.value as InstrumentCode)}>
                {instruments.map((i) => (
                  <option key={i.code} value={i.code}>
                    {i.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <span>PG 数据源</span>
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
                <option value="continuous">动态主力连续</option>
                <option value="single">指定单合约</option>
              </select>
            </label>
            <label>
              <span>K 线周期</span>
              <select
                value={timeframe}
                onChange={(e) => setTimeframe(e.target.value as SweepRequestPayload['timeframe'])}
              >
                {(Object.keys(TIMEFRAME_ORDER) as Array<SweepRequestPayload['timeframe']>).map((tf) => (
                  <option key={tf} value={tf} disabled={TIMEFRAME_ORDER[tf] < sourceMinMinutes}>
                    {tf}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {contractMode === 'continuous' ? (
            <label>
              <span>换月复权</span>
              <select value={rollAdjust} onChange={(e) => setRollAdjust(e.target.value as RollAdjustMethod)}>
                <option value="backward_additive">后复权价差平移</option>
                <option value="ratio">比例复权</option>
                <option value="raw">不复权</option>
              </select>
            </label>
          ) : (
            <label>
              <span>指定合约</span>
              <select value={contract} onChange={(e) => setContract(e.target.value)}>
                {contractInfos.map((c) => (
                  <option key={c.contract} value={c.contract}>
                    {c.contract} ({c.min_ts?.slice(5, 10) ?? ''}~{c.max_ts?.slice(5, 10) ?? ''})
                  </option>
                ))}
              </select>
            </label>
          )}

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
            <label>
              <span>开始日期</span>
              <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
            </label>
            <label>
              <span>结束日期</span>
              <input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
            </label>
            <label>
              <span>搜索方式</span>
              <select value={method} onChange={(e) => setMethod(e.target.value as SweepMethod)}>
                <option value="grid">网格全搜 (Grid)</option>
                <option value="random">随机采样 (Random)</option>
              </select>
            </label>
            <label>
              <span>最大组合数 (≤500)</span>
              <input
                type="number"
                min={1}
                max={500}
                value={maxTrials}
                onChange={(e) => setMaxTrials(Math.min(500, Math.max(1, Number(e.target.value) || 50)))}
              />
            </label>
            <label>
              <span>优化目标</span>
              <select value={objective} onChange={(e) => setObjective(e.target.value as SweepObjective)}>
                <option value="sharpe_ratio">夏普比率</option>
                <option value="calmar_ratio">卡玛比率</option>
                <option value="realized_pnl">已平仓净盈亏</option>
                <option value="total_return_pct">总收益率</option>
                <option value="profit_factor">盈亏比</option>
              </select>
            </label>
            <label>
              <span>最低交易笔数门槛</span>
              <input
                type="number"
                min={0}
                value={minTrades}
                onChange={(e) => setMinTrades(Math.max(0, Number(e.target.value) || 0))}
              />
            </label>
            <label>
              <span>样本外盲测比例 (OOS)</span>
              <select value={oosRatio} onChange={(e) => setOosRatio(Number(e.target.value))}>
                <option value={0}>0%（全样本）</option>
                <option value={0.2}>20%（80/20 切分）</option>
                <option value={0.3}>30%（70/30 切分）</option>
              </select>
            </label>
            <label>
              <span>Top 候选多起点检验</span>
              <select value={multiStartCount} onChange={(e) => setMultiStartCount(Number(e.target.value))}>
                <option value={0}>关闭</option>
                <option value={5}>5 个不同起点</option>
                <option value={8}>8 个不同起点</option>
                <option value={12}>12 个不同起点</option>
              </select>
            </label>
            <label>
              <span>指标预热缓冲 (Warmup)</span>
              <select value={warmupBars} onChange={(e) => setWarmupBars(Number(e.target.value))}>
                <option value={0}>0（不预热）</option>
                <option value={250}>250 根 K 线</option>
                <option value={500}>500 根 K 线</option>
              </select>
            </label>
            <label>
              <span>滚动向前验证 (WFA)</span>
              <select value={walkForwardFolds} onChange={(e) => setWalkForwardFolds(Number(e.target.value))}>
                <option value={0}>关闭（单次切分）</option>
                <option value={3}>3 折滚动向前</option>
                <option value={4}>4 折滚动向前</option>
                <option value={5}>5 折滚动向前</option>
              </select>
            </label>
            {costModel && (
              <label>
                <span>滑点 (ticks/bps)</span>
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

          <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
            <input
              type="checkbox"
              checked={closeOnEnd}
              onChange={(e) => setCloseOnEnd(e.target.checked)}
              style={{ width: 'auto' }}
            />
            <span>结束前自动清仓（以已平仓实盈评估）</span>
          </label>

          {error && <p className="neg" style={{ margin: 0 }}>{error}</p>}

          <div style={{ display: 'flex', gap: 8 }}>
            <button
              type="button"
              className="btn btn-primary"
              style={{ flex: 1 }}
              disabled={sweepDetail?.status === 'running' || sweepDetail?.status === 'pending'}
              onClick={() => void handleStartSweep()}
            >
              开始参数寻优
            </button>
            {(sweepDetail?.status === 'running' || sweepDetail?.status === 'pending') && (
              <button type="button" className="btn btn-danger" onClick={() => void handleCancelSweep()}>
                取消
              </button>
            )}
          </div>

          {sweepDetail && (
            <div className="badge">
              任务状态: {sweepDetail.status} · 进度: {sweepDetail.progress_done} / {sweepDetail.progress_total}
              {sweepDetail.error_message ? ` · ${sweepDetail.error_message}` : ''}
            </div>
          )}
        </section>
      </div>

      {sweepDetail?.result && (
        <>
          {activeHeatmapAxes.length >= 2 && (
            <section className="card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <strong>二维参数高原热力图（样本内最佳得分）</strong>
                <div style={{ display: 'flex', gap: 8 }}>
                  <select value={heatX} onChange={(e) => setHeatX(e.target.value)} style={{ width: 150 }}>
                    {activeHeatmapAxes.map((a) => (
                      <option key={a.name} value={a.name}>
                        X: {a.name}
                      </option>
                    ))}
                  </select>
                  <select value={heatY} onChange={(e) => setHeatY(e.target.value)} style={{ width: 150 }}>
                    {activeHeatmapAxes.map((a) => (
                      <option key={a.name} value={a.name}>
                        Y: {a.name}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
              <div ref={heatmapRef} style={{ width: '100%', height: 320 }} />
            </section>
          )}

          <section className="card">
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 8,
                flexWrap: 'wrap',
                marginBottom: 8,
              }}
            >
              <div>
                <strong>
                  寻优排行榜（样本内 {sweepDetail.result.is_bars} 根
                  {sweepDetail.result.oos_bars > 0
                    ? ` · 样本外盲测 ${sweepDetail.result.oos_bars} 根`
                    : ''}
                  ）
                </strong>
                {aiAuditModel && (
                  <span className="muted" style={{ fontSize: 12, marginLeft: 8 }}>
                    已审计 Top {Object.keys(aiAudits).length} · {aiAuditModel}
                  </span>
                )}
              </div>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void handleAiAudit()}
                disabled={aiAuditLoading || sweepDetail.result.trials.length === 0}
              >
                {aiAuditLoading ? 'AI 体检中...' : 'StartLux AI 过拟合体检 (Top 3)'}
              </button>
            </div>
            {aiAuditError && (
              <div className="neg" style={{ marginBottom: 8, fontSize: 12 }}>
                {aiAuditError}
              </div>
            )}
            <div tabIndex={0} role="region" aria-label="寻优排行榜" className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th>#</th>
                    <th>参数组合</th>
                    <th>达标</th>
                    <th>IS 收益</th>
                    <th>IS 回撤</th>
                    <th>IS 夏普</th>
                    <th>IS 笔数 / 胜率</th>
                    <th>OOS 收益</th>
                    <th>OOS 回撤</th>
                    <th>OOS 笔数</th>
                    <th>多起点胜率 / 均值 / 最差</th>
                    <th>AI 体检</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {sweepDetail.result.trials.slice(0, 50).map((t, rank) => (
                    <tr
                      key={t.trial_index}
                      style={{ cursor: t.multi_start ? 'pointer' : undefined }}
                      onClick={() => {
                        if (t.multi_start) {
                          setSelectedTrialIdx((cur) => (cur === t.trial_index ? null : t.trial_index));
                        }
                      }}
                    >
                      <td>{rank + 1}</td>
                      <td>
                        {Object.entries(t.params)
                          .map(([k, v]) => `${k}=${String(v)}`)
                          .join(', ')}
                      </td>
                      <td>{t.passed_min_trades ? '✓' : '不足'}</td>
                      <td className={t.is_metrics.total_return_pct >= 0 ? 'pos' : 'neg'}>
                        {t.is_metrics.total_return_pct.toFixed(2)}%
                      </td>
                      <td className="neg">{t.is_metrics.max_drawdown_pct.toFixed(2)}%</td>
                      <td>{t.is_metrics.sharpe_ratio?.toFixed(2) ?? '--'}</td>
                      <td>
                        {t.is_metrics.total_trades} / {t.is_metrics.win_rate_pct.toFixed(1)}%
                      </td>
                      <td className={(t.oos_metrics?.total_return_pct ?? 0) >= 0 ? 'pos' : 'neg'}>
                        {t.oos_metrics ? `${t.oos_metrics.total_return_pct.toFixed(2)}%` : '--'}
                      </td>
                      <td>{t.oos_metrics ? `${t.oos_metrics.max_drawdown_pct.toFixed(2)}%` : '--'}</td>
                      <td>{t.oos_metrics ? t.oos_metrics.total_trades : '--'}</td>
                      <td>
                        {t.multi_start ? (
                          <span>
                            {t.multi_start.positive_count}/{t.multi_start.start_count} ·{' '}
                            <span className={t.multi_start.mean_return_pct >= 0 ? 'pos' : 'neg'}>
                              {t.multi_start.mean_return_pct.toFixed(1)}%
                            </span>{' '}
                            /{' '}
                            <span className={t.multi_start.min_return_pct >= 0 ? 'pos' : 'neg'}>
                              {t.multi_start.min_return_pct.toFixed(1)}%
                            </span>
                          </span>
                        ) : (
                          '--'
                        )}
                      </td>
                      <td>
                        {(() => {
                          const audit = aiAudits[t.trial_index];
                          if (!audit) return <span className="muted">--</span>;
                          const labelMap: Record<string, string> = {
                            live_candidate: '可实盘',
                            needs_caution: '需谨慎',
                            reject_overfit: '疑似过拟合',
                          };
                          const cls =
                            audit.verdict_choice === 'live_candidate'
                              ? 'pos'
                              : audit.verdict_choice === 'reject_overfit'
                                ? 'neg'
                                : '';
                          return (
                            <span style={{ fontSize: 12, whiteSpace: 'nowrap' }}>
                              <strong className={cls}>
                                {labelMap[audit.verdict_choice ?? ''] ?? audit.verdict_choice ?? '--'}
                              </strong>{' '}
                              · 稳健 {audit.robust_score.toFixed(1)}/5 · 过拟合{' '}
                              {(audit.overfit_prob * 100).toFixed(0)}%
                            </span>
                          );
                        })()}
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn"
                          onClick={(e) => {
                            e.stopPropagation();
                            const cfg = sweepDetail.config;
                              const fallbackCost = cfg.cost_override ?? costModel ?? instruments[0]?.default_cost;
                              if (!fallbackCost) return;
                              onApplyToWorkbench({
                                strategy_id: cfg.strategy_id,
                                instrument: cfg.instrument,
                                datasource_id: cfg.datasource_id,
                                contract_mode: cfg.contract_mode,
                                contract: cfg.contract ?? null,
                                roll_adjust: cfg.roll_adjust,
                                timeframe: cfg.timeframe,
                                start_date: cfg.start_time.slice(0, 10),
                                end_date: cfg.end_time.slice(0, 10),
                                params: t.params,
                                cost: fallbackCost,
                              });
                          }}
                        >
                          应用回工作台
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {(() => {
              const picked = sweepDetail.result.trials.find(
                (t) => t.trial_index === selectedTrialIdx && t.multi_start,
              );
              if (!picked?.multi_start) return null;
              const ms = picked.multi_start;
              return (
                <div style={{ marginTop: 12, paddingTop: 12, borderTop: '1px solid var(--border)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
                    <strong>
                      多起点明细（{Object.entries(picked.params).map(([k, v]) => `${k}=${String(v)}`).join(', ')}）
                    </strong>
                    <span className="badge">
                      正收益 {ms.positive_count}/{ms.start_count} · 均值 {ms.mean_return_pct.toFixed(2)}% · 最差{' '}
                      {ms.min_return_pct.toFixed(2)}% · 最差回撤 {ms.worst_drawdown_pct.toFixed(2)}%
                    </span>
                  </div>
                  <div tabIndex={0} role="region" aria-label="选中参数多起点明细" className="table-wrapper">
                    <table>
                      <thead>
                        <tr>
                          <th>起点时间 (UTC)</th>
                          <th>评估 K 线</th>
                          <th>收益率</th>
                          <th>最大回撤</th>
                          <th>夏普</th>
                          <th>交易笔数 / 胜率</th>
                        </tr>
                      </thead>
                      <tbody>
                        {ms.runs.map((r, i) => (
                          <tr key={i}>
                            <td>{r.start_time.slice(0, 16).replace('T', ' ')}</td>
                            <td>{r.bars_count}</td>
                            <td className={r.total_return_pct >= 0 ? 'pos' : 'neg'}>
                              {r.total_return_pct.toFixed(2)}%
                            </td>
                            <td className="neg">{r.max_drawdown_pct.toFixed(2)}%</td>
                            <td>{r.sharpe_ratio?.toFixed(2) ?? '--'}</td>
                            <td>
                              {r.total_trades} / {r.win_rate_pct.toFixed(1)}%
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              );
            })()}
          </section>

          {sweepDetail.result.walk_forward && (
            <section className="card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <strong>滚动向前验证 (Walk-Forward, {sweepDetail.result.walk_forward.fold_count} 折)</strong>
                <span className="badge">
                  正收益折数 {sweepDetail.result.walk_forward.positive_folds}/
                  {sweepDetail.result.walk_forward.fold_count} · 平均 OOS 收益{' '}
                  {sweepDetail.result.walk_forward.avg_oos_return_pct.toFixed(2)}% · 复合 OOS 收益{' '}
                  {sweepDetail.result.walk_forward.compounded_oos_return_pct.toFixed(2)}% · 最差折回撤{' '}
                  {sweepDetail.result.walk_forward.worst_fold_drawdown_pct.toFixed(2)}%
                </span>
              </div>
              <div tabIndex={0} role="region" aria-label="Walk-Forward 折叠明细" className="table-wrapper">
                <table>
                  <thead>
                    <tr>
                      <th>折</th>
                      <th>训练区间 (IS)</th>
                      <th>测试区间 (OOS)</th>
                      <th>IS 选出最优参数</th>
                      <th>IS 收益</th>
                      <th>OOS 收益</th>
                      <th>OOS 回撤</th>
                      <th>OOS 笔数</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sweepDetail.result.walk_forward.folds.map((f) => (
                      <tr key={f.fold_index}>
                        <td>#{f.fold_index}</td>
                        <td>
                          {f.is_start.slice(0, 10)} ~ {f.is_end.slice(0, 10)} ({f.is_bars})
                        </td>
                        <td>
                          {f.oos_start.slice(0, 10)} ~ {f.oos_end.slice(0, 10)} ({f.oos_bars})
                        </td>
                        <td>
                          {Object.entries(f.selected_params)
                            .map(([k, v]) => `${k}=${String(v)}`)
                            .join(', ')}
                        </td>
                        <td className={f.is_metrics.total_return_pct >= 0 ? 'pos' : 'neg'}>
                          {f.is_metrics.total_return_pct.toFixed(2)}%
                        </td>
                        <td className={f.oos_metrics.total_return_pct >= 0 ? 'pos' : 'neg'}>
                          {f.oos_metrics.total_return_pct.toFixed(2)}%
                        </td>
                        <td className="neg">{f.oos_metrics.max_drawdown_pct.toFixed(2)}%</td>
                        <td>{f.oos_metrics.total_trades}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </>
      )}

      {history.length > 0 && (
        <section className="card">
          <strong style={{ display: 'block', marginBottom: 8 }}>历史寻优记录</strong>
          <div tabIndex={0} role="region" aria-label="历史寻优表" className="table-wrapper">
            <table>
              <thead>
                <tr>
                  <th>时间</th>
                  <th>策略</th>
                  <th>标的 / 周期</th>
                  <th>状态</th>
                  <th>进度</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {history.map((h) => (
                  <tr key={h.id}>
                    <td>{h.created_at?.slice(0, 19).replace('T', ' ') ?? '--'}</td>
                    <td>{h.strategy_name}</td>
                    <td>
                      {h.instrument} · {h.timeframe}
                    </td>
                    <td>
                      <span className="badge">{h.status}</span>
                    </td>
                    <td>
                      {h.progress_done} / {h.progress_total}
                    </td>
                    <td>
                      <button type="button" className="btn" onClick={() => setActiveSweepId(h.id)}>
                        查看结果
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
