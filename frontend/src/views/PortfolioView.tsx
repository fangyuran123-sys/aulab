import { useEffect, useMemo, useRef, useState } from 'react';
import { echarts, type LineSeriesOption } from '../lib/echarts';
import { api } from '../api/client';
import type {
  BacktestRunSummary,
  DataSourceMapping,
  DataSourcePreview,
  InstrumentCode,
  InstrumentSpec,
  PortfolioAllocationMode,
  PortfolioAnalysisResponse,
  PortfolioSimulateLegPayload,
  RollAdjustMethod,
  StrategySummary,
  TradingCostModel,
} from '../api/types';

interface Props {
  instruments: InstrumentSpec[];
  datasources: DataSourceMapping[];
  strategies: StrategySummary[];
  isDark: boolean;
}

type PortfolioMode = 'simulate' | 'saved';

interface SavedSelection {
  runId: string;
  weight: number;
  label: string;
}

interface PortfolioTemplate {
  name: string;
  desc: string;
  allocationMode?: PortfolioAllocationMode;
  legs: PortfolioSimulateLegPayload[];
}

const PORTFOLIO_TEMPLATES: PortfolioTemplate[] = [
  {
    name: '实盘 A 组 · 3合1 主力 (推荐)',
    desc: '首2hIB×CLV + 8H升水Qstick + 1h升水TR · 7/7全正年份 · $10k加压夏普 1.58 / OTC 2.12 (对应锁仓EA Magic 202660)',
    allocationMode: 'fixed_weights',
    legs: [
      { label: 'A1 首2hIB×CLV(1h)', strategy_id: 'builtin_first2h_ib_clv_st', timeframe: '1h', weight: 1, params: {} },
      { label: 'A2 8H升水Qstick(1h托管)', strategy_id: 'builtin_mtf_8h_contango_qstick_st', timeframe: '1h', weight: 1, params: {} },
      { label: 'A3 1h升水×TR(1h)', strategy_id: 'builtin_contango_tr_drift_chand', timeframe: '1h', weight: 1, params: {} },
    ],
  },
  {
    name: '实盘 B 组 S4 · 3合1 互补 (推荐)',
    desc: 'SMC扫流动性 + 三兵Elder(5L/3S) + 月度首周IB · 7/7全正 · $10k加压+325% / OTC Sh 2.68 (对应锁仓EA Magic 202670)',
    allocationMode: 'fixed_weights',
    legs: [
      { label: 'B1 SMC扫流动性(1h)', strategy_id: 'builtin_smc_sweep', timeframe: '1h', weight: 1, params: { use_fvg: 0, sweep_lb: 15, ema_fast: 30, ema_slow: 100, trail_atr: 5.5 } },
      { label: 'B2 三兵Elder(1h)', strategy_id: 'builtin_soldiers_elder_power', timeframe: '1h', weight: 1, params: {} },
      { label: 'B3 月度首周IB(1h)', strategy_id: 'builtin_monthly_open_week_ib', timeframe: '1h', weight: 1, params: {} },
    ],
  },
  {
    name: '实盘 C 组 · 跨周期 3合1 (54,740 组锦标赛冠军)',
    desc: '1h升水ST + 日线Wick-SAR + 6H冷静Qstick · 零吊灯跨周期 · $10k加压+265.6% / A+B+C合成MDD降至14.9% (对应锁仓EA Magic 202680)',
    allocationMode: 'fixed_weights',
    legs: [
      { label: 'C1 1h升水×TR(ST)', strategy_id: 'builtin_contango_tr_drift_st', timeframe: '1h', weight: 1, params: {} },
      { label: 'C2 日线Wick-SAR(1h托管)', strategy_id: 'builtin_mtf_1d_wick_sar', timeframe: '1h', weight: 1, params: {} },
      { label: 'C3 6H冷静Qstick(1h托管)', strategy_id: 'builtin_mtf_6h_calm_qstick_st', timeframe: '1h', weight: 1, params: {} },
    ],
  },
  {
    name: '实盘 A+B 双账户 · 6腿正交合体',
    desc: 'A组主力3腿 + B组S4互补3腿 零重叠合体 · 跨时段/1h/8H/月度全周期覆盖 · 双账户 OTC 样本外夏普 2.67',
    allocationMode: 'fixed_weights',
    legs: [
      { label: 'A1 首2hIB×CLV(1h)', strategy_id: 'builtin_first2h_ib_clv_st', timeframe: '1h', weight: 1, params: {} },
      { label: 'A2 8H升水Qstick(1h托管)', strategy_id: 'builtin_mtf_8h_contango_qstick_st', timeframe: '1h', weight: 1, params: {} },
      { label: 'A3 1h升水×TR(1h)', strategy_id: 'builtin_contango_tr_drift_chand', timeframe: '1h', weight: 1, params: {} },
      { label: 'B1 SMC扫流动性(1h)', strategy_id: 'builtin_smc_sweep', timeframe: '1h', weight: 1, params: { use_fvg: 0, sweep_lb: 15, ema_fast: 30, ema_slow: 100, trail_atr: 5.5 } },
      { label: 'B2 三兵Elder(1h)', strategy_id: 'builtin_soldiers_elder_power', timeframe: '1h', weight: 1, params: {} },
      { label: 'B3 月度首周IB(1h)', strategy_id: 'builtin_monthly_open_week_ib', timeframe: '1h', weight: 1, params: {} },
    ],
  },
  {
    name: 'Wave-3 五周期六核精简',
    desc: '1h首2hIB×CLV + 1h升水吊灯 + 6H冷静Qstick + 8H Ehlers RVI + 12H双CLV抛物线 + 1d双CLV抛物线 (月度WF-ERC+3pp死区)',
    allocationMode: 'wf_erc_deadband',
    legs: [
      { label: '首2hIB×CLV(1h)', strategy_id: 'builtin_first2h_ib_clv_st', timeframe: '1h', weight: 1, params: {} },
      { label: 'ATR升水×TR(1h)', strategy_id: 'builtin_contango_tr_drift_chand', timeframe: '1h', weight: 1, params: {} },
      { label: '冷静Qstick(6H托管)', strategy_id: 'builtin_mtf_6h_calm_qstick_st', timeframe: '1h', weight: 1, params: {} },
      { label: 'Ehlers RVI(8H托管)', strategy_id: 'builtin_mtf_8h_ehlers_rvi_sar', timeframe: '1h', weight: 1, params: {} },
      { label: '双CLV抛物线(12H托管)', strategy_id: 'builtin_mtf_12h_dual_clv_wicksar', timeframe: '1h', weight: 1, params: {} },
      { label: '双CLV抛物线(1d托管)', strategy_id: 'builtin_mtf_1d_dual_clv_wicksar', timeframe: '1h', weight: 1, params: {} },
    ],
  },
  {
    name: 'Wave-3 旗舰 H1-Wave3-Apex (18腿)',
    desc: 'M1-10 + 首2hIB线性CLV + W108升水 + 6H冷静/Stoch + 8H升水/RVI + 1d双锚 (WF-ERC+3pp死区 · 1.538加压 / 30bp仍1.002)',
    allocationMode: 'wf_erc_deadband',
    legs: [
      { label: 'Chande Qstick(1h)', strategy_id: 'builtin_chande_qstick_trend', timeframe: '1h', weight: 1, params: {} },
      { label: '月度首周IB(1h)', strategy_id: 'builtin_monthly_open_week_ib', timeframe: '1h', weight: 1, params: {} },
      { label: '三兵Elder(1h)', strategy_id: 'builtin_soldiers_elder_power', timeframe: '1h', weight: 1, params: {} },
      { label: 'CLV×TR漂移(1h)', strategy_id: 'builtin_clv_tr_drift', timeframe: '1h', weight: 1, params: {} },
      { label: 'TR漂移SAR(1h)', strategy_id: 'builtin_tr_drift_parabolic_sar', timeframe: '1h', weight: 1, params: {} },
      { label: 'VR4×TR漂移(1h)', strategy_id: 'builtin_vr4_tr_drift', timeframe: '1h', weight: 1, params: {} },
      { label: '平静波动Qstick(1h)', strategy_id: 'builtin_calm_atr_qstick', timeframe: '1h', weight: 1, params: {} },
      { label: 'SuperTrend IAR(1h)', strategy_id: 'builtin_supertrend_iar_trend', timeframe: '1h', weight: 1, params: {} },
      { label: 'BOP×VR4(1h)', strategy_id: 'builtin_bop_vr4_commitment', timeframe: '1h', weight: 1, params: {} },
      { label: 'Ehlers RVI(1h)', strategy_id: 'builtin_ehlers_rvi_vigor', timeframe: '1h', weight: 1, params: {} },
      { label: '首2hIB×CLV(1h)', strategy_id: 'builtin_first2h_ib_clv_st', timeframe: '1h', weight: 1, params: {} },
      { label: 'ATR升水吊灯(1h)', strategy_id: 'builtin_contango_tr_drift_chand', timeframe: '1h', weight: 1, params: {} },
      { label: '6H冷静Qstick', strategy_id: 'builtin_mtf_6h_calm_qstick_st', timeframe: '1h', weight: 1, params: {} },
      { label: '6H Stoch锁', strategy_id: 'builtin_mtf_6h_stoch_lock_st', timeframe: '1h', weight: 1, params: {} },
      { label: '8H升水Qstick', strategy_id: 'builtin_mtf_8h_contango_qstick_st', timeframe: '1h', weight: 1, params: {} },
      { label: '8H Ehlers RVI', strategy_id: 'builtin_mtf_8h_ehlers_rvi_sar', timeframe: '1h', weight: 1, params: {} },
      { label: '1d SMA20抛物线', strategy_id: 'builtin_mtf_1d_wick_sar', timeframe: '1h', weight: 1, params: {} },
      { label: '1d双CLV抛物线', strategy_id: 'builtin_mtf_1d_dual_clv_wicksar', timeframe: '1h', weight: 1, params: {} },
    ],
  },
  {
    name: '实盘稳健三叉戟',
    desc: 'SMC纯扫荡(1h) + 日内突破(15m) + Kalman+Hurst(1h)',
    allocationMode: 'fixed_weights',
    legs: [
      {
        label: 'SMC纯扫荡(1h)',
        strategy_id: 'builtin_smc_sweep',
        timeframe: '1h',
        weight: 1,
        params: { use_fvg: 0, sweep_lb: 15, ema_fast: 30, ema_slow: 100, trail_atr: 5.5 },
      },
      {
        label: '日内突破(15m)',
        strategy_id: 'builtin_intraday_breakout_atr',
        timeframe: '15m',
        weight: 1,
        params: { breakeven_atr: 2.0, breakeven_offset: 1.0, trail_atr: 0.0 },
      },
      {
        label: 'Kalman+Hurst(1h)',
        strategy_id: 'builtin_kalman_hurst_regime',
        timeframe: '1h',
        weight: 1,
        params: {},
      },
    ],
  },
  {
    name: 'SMC 15m+1h 双频共振',
    desc: 'SMC+FVG五维评分55(15m) + SMC纯扫荡(1h)',
    allocationMode: 'fixed_weights',
    legs: [
      {
        label: 'SMC+FVG评分55(15m)',
        strategy_id: 'builtin_smc_sweep',
        timeframe: '15m',
        weight: 1,
        params: { sweep_lb: 10, ema_fast: 15, ema_slow: 50, use_fvg: 1, min_fvg_score: 55, trail_atr: 3.5 },
      },
      {
        label: 'SMC纯扫荡(1h)',
        strategy_id: 'builtin_smc_sweep',
        timeframe: '1h',
        weight: 1,
        params: { use_fvg: 0, sweep_lb: 15, ema_fast: 30, ema_slow: 100, trail_atr: 5.5 },
      },
    ],
  },
  {
    name: '长牛高收益互补双核',
    desc: 'RSRS+Keltner双引擎(1h) + SMC+FVG(1h)',
    allocationMode: 'fixed_weights',
    legs: [
      {
        label: 'RSRS+Keltner(1h)',
        strategy_id: 'builtin_rsrs_keltner_dual',
        timeframe: '1h',
        weight: 1,
        params: { rsrs_atr_stop: 0.0, rsrs_lots: 1, keltner_lots: 1 },
      },
      {
        label: 'SMC+FVG(1h)',
        strategy_id: 'builtin_smc_sweep',
        timeframe: '1h',
        weight: 1,
        params: { sweep_lb: 10, ema_fast: 15, ema_slow: 50, use_fvg: 1, min_fvg_score: 0, trail_atr: 3.5 },
      },
    ],
  },
  {
    name: '低回撤趋势双核',
    desc: 'SMC+FVG(1h) + ADX纯趋势腿(1h)',
    allocationMode: 'fixed_weights',
    legs: [
      {
        label: 'SMC+FVG(1h)',
        strategy_id: 'builtin_smc_sweep',
        timeframe: '1h',
        weight: 1,
        params: { sweep_lb: 10, ema_fast: 15, ema_slow: 50, use_fvg: 1, min_fvg_score: 0, trail_atr: 3.5 },
      },
      {
        label: 'ADX纯趋势(#9,1h)',
        strategy_id: 'builtin_adx_regime_dual',
        timeframe: '1h',
        weight: 1,
        params: { adx_trend_min: 25.0, donchian_period: 30, trend_trail_atr: 5.5, max_hold_bars: 36, mr_lots: 0, trend_lots: 1 },
      },
    ],
  },
];

const LEG_COLORS = [
  '#3b82f6', '#10b981', '#a855f7', '#06b6d4', '#f97316', '#ec4899',
  '#14b8a6', '#8b5cf6', '#eab308', '#f43f5e', '#6366f1', '#22c55e',
];

const TIMEFRAME_MINUTES: Record<string, number> = {
  '1m': 1,
  '5m': 5,
  '15m': 15,
  '1h': 60,
  '1d': 1440,
};

export function PortfolioView({ instruments, datasources, strategies, isDark }: Props) {
  const [mode, setMode] = useState<PortfolioMode>('simulate');

  // Parallel simulate state
  const [instrument, setInstrument] = useState<InstrumentCode>('XAU');
  const [datasourceId, setDatasourceId] = useState<string>('');
  const [contractMode, setContractMode] = useState<'continuous' | 'single'>('single');
  const [contract, setContract] = useState<string>('XAUUSD.OTC');
  const [contractInfos, setContractInfos] = useState<DataSourcePreview['contracts']>([]);
  const [rollAdjust, setRollAdjust] = useState<RollAdjustMethod>('backward_additive');
  const [startDate, setStartDate] = useState<string>('2026-09-22');
  const [endDate, setEndDate] = useState<string>(() => new Date().toISOString().slice(0, 10));
  const [warmupBars, setWarmupBars] = useState<number>(250);
  const [baseCapital, setBaseCapital] = useState<number>(10000);
  const [allocationMode, setAllocationMode] = useState<PortfolioAllocationMode>('wf_erc_deadband');
  const [ercLookbackDays, setErcLookbackDays] = useState<number>(252);
  const [deadbandPct, setDeadbandPct] = useState<number>(3.0);
  const [turnoverBps, setTurnoverBps] = useState<number>(5.0);
  const [costModel, setCostModel] = useState<TradingCostModel | null>(null);
  const [legs, setLegs] = useState<PortfolioSimulateLegPayload[]>(() => PORTFOLIO_TEMPLATES[0].legs);

  // Saved runs overlay state
  const [savedRuns, setSavedRuns] = useState<BacktestRunSummary[]>([]);
  const [selectedSaved, setSelectedSaved] = useState<Record<string, SavedSelection>>({});

  // Results & UI state
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string>('');
  const [analysis, setAnalysis] = useState<PortfolioAnalysisResponse | null>(null);

  const equityChartRef = useRef<HTMLDivElement | null>(null);
  const heatmapRef = useRef<HTMLDivElement | null>(null);

  const instSources = useMemo(
    () => datasources.filter((d) => d.instrument === instrument),
    [datasources, instrument],
  );
  const currentDs = useMemo(
    () => datasources.find((d) => d.id === datasourceId) ?? null,
    [datasources, datasourceId],
  );

  useEffect(() => {
    const instSpec = instruments.find((i) => i.code === instrument);
    if (instSpec) {
      if (instrument === 'XAU') {
        setCostModel({
          initial_capital: 10000,
          margin_mode: 'rate',
          margin_rate: 0.05,
          fixed_margin: 0,
          contract_size: 4,
          commission_mode: 'ratio',
          commission_value: 0,
          slippage_mode: 'bps',
          slippage_value: 1.5,
        });
      } else {
        setCostModel({ ...instSpec.default_cost });
      }
    }
    const preferred = instSources.find((d) => d.source_timeframe === '1m') ?? instSources[0];
    if (preferred?.id) {
      setDatasourceId(preferred.id);
      setContractMode(instrument === 'XAU' ? 'single' : 'continuous');
    } else {
      setDatasourceId('');
    }
  }, [instrument, instruments, instSources]);

  useEffect(() => {
    if (!datasourceId) return;
    let cancelled = false;
    void api
      .previewDatasource(datasourceId)
      .then((pv) => {
        if (cancelled) return;
        setContractInfos(pv.contracts);
        if (pv.contracts.length > 0) {
          const picked = pv.contracts[0];
          setContract(picked.contract);
          if (picked.min_ts && picked.max_ts) {
            setStartDate(picked.min_ts.slice(0, 10));
            setEndDate(picked.max_ts.slice(0, 10));
          }
        }
      })
      .catch(() => {
        if (!cancelled) setContractInfos([]);
      });
    return () => {
      cancelled = true;
    };
  }, [datasourceId]);

  useEffect(() => {
    void api
      .listBacktests()
      .then((rows) => setSavedRuns(rows.filter((r) => r.status === 'succeeded' && r.metrics)))
      .catch(() => null);
  }, []);

  // Automatically clamp leg timeframes if user switches to a coarser source timeframe (e.g. 1h Dukascopy).
  useEffect(() => {
    if (!currentDs) return;
    const minMinutes = TIMEFRAME_MINUTES[currentDs.source_timeframe] ?? 1;
    setLegs((prev) =>
      prev.map((leg) =>
        (TIMEFRAME_MINUTES[leg.timeframe] ?? 15) < minMinutes
          ? { ...leg, timeframe: currentDs.source_timeframe as PortfolioSimulateLegPayload['timeframe'] }
          : leg,
      ),
    );
  }, [currentDs]);

  function applyTemplate(tpl: PortfolioTemplate) {
    if (tpl.allocationMode) {
      setAllocationMode(tpl.allocationMode);
    }
    const minMinutes = TIMEFRAME_MINUTES[currentDs?.source_timeframe ?? '1m'] ?? 1;
    setLegs(
      tpl.legs.map((l) => ({
        ...l,
        params: { ...l.params },
        timeframe:
          (TIMEFRAME_MINUTES[l.timeframe] ?? 15) < minMinutes
            ? ((currentDs?.source_timeframe ?? '1h') as PortfolioSimulateLegPayload['timeframe'])
            : l.timeframe,
      })),
    );
  }

  function applyQuickDatasource(targetId: string) {
    const ds = datasources.find((d) => d.id === targetId);
    if (!ds || !ds.id) return;
    setInstrument(ds.instrument);
    setDatasourceId(ds.id);
    if (ds.instrument === 'XAU') {
      setContractMode('single');
    }
  }

  function addLeg() {
    if (legs.length >= 24 || strategies.length === 0) return;
    const first = strategies[0];
    const minMinutes = TIMEFRAME_MINUTES[currentDs?.source_timeframe ?? '1m'] ?? 1;
    const tf =
      (TIMEFRAME_MINUTES[first.default_timeframe] ?? 15) < minMinutes
        ? (currentDs?.source_timeframe ?? '1h')
        : first.default_timeframe;
    setLegs((prev) => [
      ...prev,
      {
        strategy_id: first.id,
        timeframe: tf as PortfolioSimulateLegPayload['timeframe'],
        params: {},
        weight: 1,
        label: `${first.name} (${tf})`,
      },
    ]);
  }

  function removeLeg(idx: number) {
    if (legs.length <= 2) return;
    setLegs((prev) => prev.filter((_, i) => i !== idx));
  }

  function toggleSavedRun(run: BacktestRunSummary) {
    setSelectedSaved((prev) => {
      const next = { ...prev };
      if (next[run.id]) {
        delete next[run.id];
      } else if (Object.keys(next).length < 24) {
        next[run.id] = {
          runId: run.id,
          weight: 1,
          label: `${run.strategy_name} (${run.timeframe})`,
        };
      }
      return next;
    });
  }

  async function handleRunSimulate() {
    if (!datasourceId) {
      setError('请先选择行情数据源');
      return;
    }
    setError('');
    setLoading(true);
    try {
      const res = await api.simulatePortfolio({
        instrument,
        datasource_id: datasourceId,
        contract_mode: contractMode,
        contract: contractMode === 'single' ? contract || null : null,
        roll_adjust: rollAdjust,
        start_time: `${startDate}T00:00:00Z`,
        end_time: `${endDate}T23:59:59Z`,
        warmup_bars: warmupBars,
        close_on_end: true,
        cost_override: costModel,
        base_capital: baseCapital,
        allocation_mode: allocationMode,
        erc_lookback_days: ercLookbackDays,
        deadband_pct: deadbandPct,
        rebalance_turnover_bps: turnoverBps,
        legs,
      });
      setAnalysis(res);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }

  async function handleRunSavedAnalyze() {
    const items = Object.values(selectedSaved).map((s) => ({
      run_id: s.runId,
      weight: s.weight,
      label: s.label,
    }));
    if (items.length < 2) {
      setError('请至少勾选 2 条已完成的同币种历史回测记录');
      return;
    }
    setError('');
    setLoading(true);
    try {
      const res = await api.analyzePortfolio({
        items,
        base_capital: baseCapital,
        allocation_mode: allocationMode,
        erc_lookback_days: ercLookbackDays,
        deadband_pct: deadbandPct,
        rebalance_turnover_bps: turnoverBps,
      });
      setAnalysis(res);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }

  // Render ECharts 1: Combined Portfolio Return vs Legs + Portfolio Drawdown
  useEffect(() => {
    const el = equityChartRef.current;
    if (!el || !analysis || analysis.curve.length === 0) return;

    const chart = echarts.init(el);
    const textColor = isDark ? '#e6edf3' : '#161c24';
    const mutedColor = isDark ? '#93a0b2' : '#5c6675';
    const gridColor = isDark ? '#2d3643' : '#e5e9f0';

    const times = analysis.curve.map((pt) => pt.timestamp.slice(0, 16).replace('T', ' '));
    const portSeries: LineSeriesOption = {
      name: '组合净值收益率 (%)',
      type: 'line',
      data: analysis.curve.map((pt) => Number(pt.portfolio_return_pct.toFixed(2))),
      smooth: false,
      showSymbol: false,
      lineStyle: { width: 3, color: isDark ? '#f59e0b' : '#b47d14' },
      itemStyle: { color: isDark ? '#f59e0b' : '#b47d14' },
      z: 10,
    };

    const legSeries: LineSeriesOption[] = analysis.legs.map((leg, i) => ({
      name: leg.label,
      type: 'line',
      data: analysis.curve.map((pt) => Number((pt.leg_returns_pct[leg.label] ?? 0).toFixed(2))),
      smooth: false,
      showSymbol: false,
      lineStyle: { width: 1.5, type: 'dashed', color: LEG_COLORS[i % LEG_COLORS.length] },
      itemStyle: { color: LEG_COLORS[i % LEG_COLORS.length] },
    }));

    const ddSeries: LineSeriesOption = {
      name: '组合回撤 (%)',
      type: 'line',
      xAxisIndex: 1,
      yAxisIndex: 1,
      data: analysis.curve.map((pt) => Number((-pt.portfolio_drawdown_pct).toFixed(2))),
      showSymbol: false,
      lineStyle: { width: 1.5, color: '#ef4444' },
      areaStyle: { color: 'rgba(239, 68, 68, 0.22)' },
      itemStyle: { color: '#ef4444' },
    };

    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
      legend: {
        top: 0,
        textStyle: { color: textColor, fontSize: 12 },
      },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [
        { left: 56, right: 24, top: 44, height: '52%' },
        { left: 56, right: 24, top: '69%', height: '21%' },
      ],
      xAxis: [
        { type: 'category', data: times, boundaryGap: false, axisLabel: { show: false }, axisLine: { lineStyle: { color: gridColor } } },
        { type: 'category', gridIndex: 1, data: times, boundaryGap: false, axisLabel: { color: mutedColor, fontSize: 11 }, axisLine: { lineStyle: { color: gridColor } } },
      ],
      yAxis: [
        { type: 'value', name: '累计收益 %', nameTextStyle: { color: mutedColor }, axisLabel: { color: mutedColor, formatter: '{value}%' }, splitLine: { lineStyle: { color: gridColor } } },
        { type: 'value', gridIndex: 1, name: '回撤 %', nameTextStyle: { color: mutedColor }, axisLabel: { color: mutedColor, formatter: '{value}%' }, splitLine: { lineStyle: { color: gridColor } } },
      ],
      series: [portSeries, ...legSeries, ddSeries],
    });

    const onResize = () => chart.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.dispose();
    };
  }, [analysis, isDark]);

  // Render ECharts 2: Daily Return Correlation Heatmap
  useEffect(() => {
    const el = heatmapRef.current;
    if (!el || !analysis || analysis.correlation_labels.length < 2) return;

    const chart = echarts.init(el);
    const labels = analysis.correlation_labels;
    const textColor = isDark ? '#e6edf3' : '#161c24';
    const data: Array<[number, number, number]> = [];
    for (let i = 0; i < labels.length; i++) {
      for (let j = 0; j < labels.length; j++) {
        data.push([j, i, Number(analysis.correlation_matrix[i][j].toFixed(2))]);
      }
    }

    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: {
        position: 'top',
        formatter: (p: { value: [number, number, number] }) => {
          const [x, y, v] = p.value;
          return `${labels[y]} vs ${labels[x]}<br/>日收益相关性: <b>${v.toFixed(2)}</b>`;
        },
      },
      grid: { left: 130, right: 32, top: 24, bottom: 72 },
      xAxis: {
        type: 'category',
        data: labels,
        axisLabel: { color: textColor, fontSize: 11, interval: 0, rotate: 18 },
        splitArea: { show: true },
      },
      yAxis: {
        type: 'category',
        data: labels,
        inverse: true,
        axisLabel: { color: textColor, fontSize: 11 },
        splitArea: { show: true },
      },
      visualMap: {
        min: -1,
        max: 1,
        calculable: false,
        orient: 'horizontal',
        left: 'center',
        bottom: 6,
        inRange: {
          color: ['#16a34a', '#22c55e', '#e5e7eb', '#f59e0b', '#dc2626'],
        },
        textStyle: { color: textColor, fontSize: 11 },
      },
      series: [
        {
          type: 'heatmap',
          data,
          label: { show: true, color: '#111827', fontWeight: 'bold' },
          emphasis: { itemStyle: { shadowBlur: 8, shadowColor: 'rgba(0,0,0,0.4)' } },
        },
      ],
    });

    const onResize = () => chart.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.dispose();
    };
  }, [analysis, isDark]);

  const dukaDs = datasources.find((d) => d.id === 'xau-dukascopy-bid-1h');
  const marketDs = datasources.find((d) => d.id === 'xau-market-1m');

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
          <div>
            <h1 style={{ margin: 0, fontSize: 18 }}>组合相关性 &amp; 多策略净值叠加器</h1>
            <p style={{ margin: '4px 0 0', fontSize: 13, color: 'var(--muted)' }}>
              按权重把多条独立子策略合成为真实组合净值，直观对比分散化后的回撤降幅、夏普提升与日收益相关性矩阵。
            </p>
          </div>
          <div className="tab-strip">
            <button
              type="button"
              className="tab-btn"
              aria-selected={mode === 'simulate'}
              onClick={() => setMode('simulate')}
            >
              一键并行模拟组合
            </button>
            <button
              type="button"
              className="tab-btn"
              aria-selected={mode === 'saved'}
              onClick={() => setMode('saved')}
            >
              从历史回测记录叠加
            </button>
          </div>
        </div>

        {mode === 'simulate' ? (
          <>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <span style={{ fontSize: 12, color: 'var(--muted)', fontWeight: 600 }}>组合模板:</span>
              {PORTFOLIO_TEMPLATES.map((tpl) => (
                <button
                  key={tpl.name}
                  type="button"
                  className="secondary"
                  title={tpl.desc}
                  onClick={() => applyTemplate(tpl)}
                >
                  {tpl.name}
                </button>
              ))}
              {marketDs?.id && (
                <button
                  type="button"
                  className="secondary"
                  onClick={() => applyQuickDatasource(marketDs.id ?? '')}
                >
                  切近2月 XAU(1m源)
                </button>
              )}
              {dukaDs?.id && (
                <button
                  type="button"
                  className="secondary"
                  onClick={() => applyQuickDatasource(dukaDs.id ?? '')}
                >
                  切7.5年 Dukascopy(1h源)
                </button>
              )}
            </div>

            <div className="grid-4">
              <label>
                <span className="field-label">标的</span>
                <select value={instrument} onChange={(e) => setInstrument(e.target.value as InstrumentCode)}>
                  {instruments.map((i) => (
                    <option key={i.code} value={i.code}>
                      {i.code} ({i.name})
                    </option>
                  ))}
                </select>
              </label>

              <label>
                <span className="field-label">数据源</span>
                <select value={datasourceId} onChange={(e) => setDatasourceId(e.target.value)}>
                  {instSources
                    .filter((d) => Boolean(d.id))
                    .map((d) => (
                      <option key={d.id ?? d.name} value={d.id ?? ''}>
                        {d.name} ({d.source_timeframe})
                      </option>
                    ))}
                </select>
              </label>

              <label>
                <span className="field-label">合约 / 连续模式</span>
                {instrument === 'XAU' || contractMode === 'single' ? (
                  <select value={contract} onChange={(e) => setContract(e.target.value)}>
                    {contractInfos.map((c) => (
                      <option key={c.contract} value={c.contract}>
                        {c.contract} ({c.count} bars)
                      </option>
                    ))}
                  </select>
                ) : (
                  <select value={rollAdjust} onChange={(e) => setRollAdjust(e.target.value as RollAdjustMethod)}>
                    <option value="backward_additive">主力连续 · 后复权</option>
                    <option value="ratio">主力连续 · 比例复权</option>
                    <option value="raw">主力连续 · 不复权</option>
                  </select>
                )}
              </label>

              <label>
                <span className="field-label">组合基准本金</span>
                <input
                  type="number"
                  min={100}
                  step={1000}
                  value={baseCapital}
                  onChange={(e) => setBaseCapital(Math.max(100, Number(e.target.value) || 10000))}
                />
              </label>
            </div>

            <div className="grid-4">
              <label>
                <span className="field-label">开始日期 (UTC)</span>
                <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
              </label>
              <label>
                <span className="field-label">结束日期 (UTC)</span>
                <input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
              </label>
              <label>
                <span className="field-label">预热 K 线数</span>
                <input
                  type="number"
                  min={0}
                  max={1000}
                  value={warmupBars}
                  onChange={(e) => setWarmupBars(Math.max(0, Number(e.target.value) || 0))}
                />
              </label>
              <label>
                <span className="field-label">单腿合约乘数 (XAU 4=0.04手)</span>
                <input
                  type="number"
                  min={0.1}
                  step={1}
                  value={costModel?.contract_size ?? 4}
                  onChange={(e) =>
                    setCostModel((prev) =>
                      prev ? { ...prev, contract_size: Math.max(0.1, Number(e.target.value) || 1) } : prev,
                    )
                  }
                />
              </label>
            </div>

            <div className="grid-4">
              <label>
                <span className="field-label">组合配置器 (Allocator)</span>
                <select
                  value={allocationMode}
                  onChange={(e) => setAllocationMode(e.target.value as PortfolioAllocationMode)}
                >
                  <option value="wf_erc_deadband">月度 WF-ERC + 死区调仓 (推荐)</option>
                  <option value="wf_erc">月度 WF-ERC (严格因果风险平价)</option>
                  <option value="fixed_weights">固定权重 (静态叠加)</option>
                </select>
              </label>
              <label>
                <span className="field-label">ERC 滚动窗口 (交易日)</span>
                <input
                  type="number"
                  min={30}
                  max={504}
                  disabled={allocationMode === 'fixed_weights'}
                  value={ercLookbackDays}
                  onChange={(e) => setErcLookbackDays(Math.max(30, Math.min(504, Number(e.target.value) || 252)))}
                />
              </label>
              <label>
                <span className="field-label">死区阈值 (pp)</span>
                <input
                  type="number"
                  min={0}
                  max={20}
                  step={0.5}
                  disabled={allocationMode !== 'wf_erc_deadband'}
                  value={deadbandPct}
                  onChange={(e) => setDeadbandPct(Math.max(0, Math.min(20, Number(e.target.value) || 0)))}
                />
              </label>
              <label>
                <span className="field-label">调仓换手成本 (bp)</span>
                <input
                  type="number"
                  min={0}
                  max={50}
                  step={1}
                  disabled={allocationMode === 'fixed_weights'}
                  value={turnoverBps}
                  onChange={(e) => setTurnoverBps(Math.max(0, Math.min(50, Number(e.target.value) || 0)))}
                />
              </label>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <span className="field-label" style={{ margin: 0 }}>
                  组合子策略配置 ({legs.length}/24)
                </span>
                <button type="button" className="secondary" disabled={legs.length >= 24} onClick={addLeg}>
                  + 添加子策略
                </button>
              </div>

              {legs.map((leg, idx) => (
                <div
                  key={`${leg.strategy_id}_${idx}`}
                  style={{
                    display: 'grid',
                    gridTemplateColumns: '1.2fr 1.6fr 0.7fr 0.6fr auto',
                    gap: 8,
                    alignItems: 'center',
                    padding: '8px 10px',
                    background: 'var(--surface-alt)',
                    borderRadius: 8,
                    border: '1px solid var(--border)',
                  }}
                >
                  <input
                    type="text"
                    value={leg.label ?? ''}
                    placeholder={`子腿 ${idx + 1}`}
                    onChange={(e) =>
                      setLegs((prev) =>
                        prev.map((item, i) => (i === idx ? { ...item, label: e.target.value } : item)),
                      )
                    }
                  />
                  <select
                    value={leg.strategy_id}
                    onChange={(e) => {
                      const nextId = e.target.value;
                      const found = strategies.find((s) => s.id === nextId);
                      setLegs((prev) =>
                        prev.map((item, i) =>
                          i === idx
                            ? {
                                ...item,
                                strategy_id: nextId,
                                params: {},
                                label: found ? `${found.name} (${item.timeframe})` : item.label,
                              }
                            : item,
                        ),
                      );
                    }}
                  >
                    {strategies.map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.name}
                      </option>
                    ))}
                  </select>

                  <select
                    value={leg.timeframe}
                    onChange={(e) =>
                      setLegs((prev) =>
                        prev.map((item, i) =>
                          i === idx
                            ? {
                                ...item,
                                timeframe: e.target.value as PortfolioSimulateLegPayload['timeframe'],
                              }
                            : item,
                        ),
                      )
                    }
                  >
                    {(['5m', '15m', '1h', '1d'] as const).map((tf) => {
                      const srcMin = TIMEFRAME_MINUTES[currentDs?.source_timeframe ?? '1m'] ?? 1;
                      const disabled = (TIMEFRAME_MINUTES[tf] ?? 15) < srcMin;
                      return (
                        <option key={tf} value={tf} disabled={disabled}>
                          {tf}
                        </option>
                      );
                    })}
                  </select>

                  <input
                    type="number"
                    min={0.1}
                    step={0.5}
                    title="权重"
                    value={leg.weight}
                    onChange={(e) =>
                      setLegs((prev) =>
                        prev.map((item, i) =>
                          i === idx ? { ...item, weight: Math.max(0.1, Number(e.target.value) || 1) } : item,
                        ),
                      )
                    }
                  />

                  <button
                    type="button"
                    className="secondary"
                    disabled={legs.length <= 2}
                    onClick={() => removeLeg(idx)}
                  >
                    移除
                  </button>
                </div>
              ))}
            </div>

            <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
              <button type="button" disabled={loading || legs.length < 2} onClick={() => void handleRunSimulate()}>
                {loading ? '并行计算组合中...' : '运行并行组合分析'}
              </button>
              <span style={{ fontSize: 12, color: 'var(--muted)' }}>
                所有子腿共享同一段对齐净值区间并按资金权重加总
              </span>
            </div>
          </>
        ) : (
          <>
            <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
              <label style={{ width: 180 }}>
                <span className="field-label">组合基准本金</span>
                <input
                  type="number"
                  min={100}
                  step={1000}
                  value={baseCapital}
                  onChange={(e) => setBaseCapital(Math.max(100, Number(e.target.value) || 10000))}
                />
              </label>
              <button
                type="button"
                disabled={loading || Object.keys(selectedSaved).length < 2}
                onClick={() => void handleRunSavedAnalyze()}
              >
                {loading ? '计算中...' : `叠加分析已选 (${Object.keys(selectedSaved).length} 条)`}
              </button>
              <span style={{ fontSize: 12, color: 'var(--muted)' }}>
                仅支持同币种回测记录叠加，自动取共同重叠时间区间
              </span>
            </div>

            <div className="table-wrapper" style={{ maxHeight: 280 }}>
              <table>
                <thead>
                  <tr>
                    <th>选择</th>
                    <th>策略</th>
                    <th>标的 / 周期</th>
                    <th>时间区间</th>
                    <th>收益率</th>
                    <th>最大回撤</th>
                    <th>权重</th>
                  </tr>
                </thead>
                <tbody>
                  {savedRuns.map((run) => {
                    const sel = selectedSaved[run.id];
                    const ret = run.metrics?.total_return_pct ?? 0;
                    return (
                      <tr key={run.id}>
                        <td>
                          <input
                            type="checkbox"
                            checked={Boolean(sel)}
                            onChange={() => toggleSavedRun(run)}
                          />
                        </td>
                        <td>{run.strategy_name}</td>
                        <td>
                          {run.instrument} · {run.timeframe} ({run.metrics?.currency ?? '--'})
                        </td>
                        <td>
                          {run.start_time.slice(0, 10)} ~ {run.end_time.slice(0, 10)}
                        </td>
                        <td className={ret >= 0 ? 'pos' : 'neg'} style={{ fontWeight: 600 }}>
                          {ret >= 0 ? '+' : ''}
                          {ret.toFixed(2)}%
                        </td>
                        <td className="neg">{(run.metrics?.max_drawdown_pct ?? 0).toFixed(2)}%</td>
                        <td style={{ width: 90 }}>
                          {sel ? (
                            <input
                              type="number"
                              min={0.1}
                              step={0.5}
                              value={sel.weight}
                              onChange={(e) =>
                                setSelectedSaved((prev) => ({
                                  ...prev,
                                  [run.id]: { ...sel, weight: Math.max(0.1, Number(e.target.value) || 1) },
                                }))
                              }
                            />
                          ) : (
                            '--'
                          )}
                        </td>
                      </tr>
                    );
                  })}
                  {savedRuns.length === 0 && (
                    <tr>
                      <td colSpan={7} style={{ textAlign: 'center', color: 'var(--muted)' }}>
                        暂无已完成的回测记录，请先在左侧切换为「一键并行模拟组合」或到工作台跑几条回测。
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </>
        )}

        {error && (
          <div className="error-banner" role="alert">
            {error}
          </div>
        )}
      </section>

      {analysis && (
        <>
          <section className="kpi-grid">
            <div className="kpi-card">
              <div className="kpi-label">组合总收益率 ({analysis.metrics.currency})</div>
              <div className={`kpi-value ${analysis.metrics.total_return_pct >= 0 ? 'pos' : 'neg'}`}>
                {analysis.metrics.total_return_pct >= 0 ? '+' : ''}
                {analysis.metrics.total_return_pct.toFixed(2)}%
              </div>
              <div className="kpi-sub">
                期末 {analysis.metrics.final_equity.toLocaleString()} ({analysis.metrics.annualized_return_pct.toFixed(1)}% 年化)
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">组合最大回撤</div>
              <div className="kpi-value neg">{analysis.metrics.max_drawdown_pct.toFixed(2)}%</div>
              <div className="kpi-sub">
                单腿加权均值 {analysis.metrics.weighted_avg_drawdown_pct.toFixed(2)}% (降幅{' '}
                <strong className={analysis.metrics.drawdown_reduction_pct >= 0 ? 'pos' : 'neg'}>
                  {analysis.metrics.drawdown_reduction_pct >= 0 ? '-' : '+'}
                  {Math.abs(analysis.metrics.drawdown_reduction_pct).toFixed(2)}%
                </strong>
                )
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">组合夏普 / 卡玛</div>
              <div className="kpi-value">
                {analysis.metrics.sharpe_ratio !== null && analysis.metrics.sharpe_ratio !== undefined
                  ? analysis.metrics.sharpe_ratio.toFixed(2)
                  : '--'}{' '}
                /{' '}
                {analysis.metrics.calmar_ratio !== null && analysis.metrics.calmar_ratio !== undefined
                  ? analysis.metrics.calmar_ratio.toFixed(2)
                  : '--'}
              </div>
              <div className="kpi-sub">
                年化波动率 {analysis.metrics.volatility_pct ?? '--'}%
                {analysis.metrics.annualized_turnover_pct !== null &&
                analysis.metrics.annualized_turnover_pct !== undefined
                  ? ` · 换手 ${analysis.metrics.annualized_turnover_pct.toFixed(1)}%/年 (${analysis.metrics.rebalance_count ?? 0}次)`
                  : ''}
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">平均两两相关性</div>
              <div
                className={`kpi-value ${
                  (analysis.metrics.avg_pairwise_correlation ?? 0) <= 0.3 ? 'pos' : ''
                }`}
              >
                {analysis.metrics.avg_pairwise_correlation !== null &&
                analysis.metrics.avg_pairwise_correlation !== undefined
                  ? analysis.metrics.avg_pairwise_correlation.toFixed(2)
                  : '--'}
              </div>
              <div className="kpi-sub">
                重叠区间 {analysis.metrics.overlap_start.slice(0, 10)} ~ {analysis.metrics.overlap_end.slice(0, 10)} (
                {analysis.metrics.correlation_days} 日
                {analysis.metrics.effective_n ? ` · 有效腿数 ${analysis.metrics.effective_n.toFixed(1)}` : ''})
              </div>
            </div>
          </section>

          <div style={{ display: 'grid', gridTemplateColumns: '1.45fr 1fr', gap: 16 }}>
            <section className="card">
              <h2 style={{ margin: '0 0 8px', fontSize: 15 }}>组合 vs 子策略累计收益率与水下回撤</h2>
              <div ref={equityChartRef} style={{ width: '100%', height: 400 }} />
            </section>

            <section className="card">
              <h2 style={{ margin: '0 0 8px', fontSize: 15 }}>日收益相关性矩阵 (Pearson)</h2>
              <div ref={heatmapRef} style={{ width: '100%', height: 400 }} />
            </section>
          </div>

          <section className="card">
            <h2 style={{ margin: '0 0 10px', fontSize: 15 }}>子策略对比明细（同一重叠窗口）</h2>
            <div className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th>子策略标签</th>
                    <th>周期</th>
                    <th>归一化权重</th>
                    <th>总收益率</th>
                    <th>年化收益</th>
                    <th>最大回撤</th>
                    <th>夏普</th>
                    <th>卡玛</th>
                    <th>波动率</th>
                    <th>成交笔数</th>
                  </tr>
                </thead>
                <tbody>
                  {analysis.legs.map((leg) => (
                    <tr key={leg.label}>
                      <td style={{ fontWeight: 600 }}>{leg.label}</td>
                      <td>
                        <span className="badge">{leg.timeframe}</span>
                      </td>
                      <td>{(leg.normalized_weight * 100).toFixed(1)}%</td>
                      <td className={leg.total_return_pct >= 0 ? 'pos' : 'neg'} style={{ fontWeight: 600 }}>
                        {leg.total_return_pct >= 0 ? '+' : ''}
                        {leg.total_return_pct.toFixed(2)}%
                      </td>
                      <td>{leg.annualized_return_pct.toFixed(2)}%</td>
                      <td className="neg">{leg.max_drawdown_pct.toFixed(2)}%</td>
                      <td>{leg.sharpe_ratio !== null && leg.sharpe_ratio !== undefined ? leg.sharpe_ratio.toFixed(2) : '--'}</td>
                      <td>{leg.calmar_ratio !== null && leg.calmar_ratio !== undefined ? leg.calmar_ratio.toFixed(2) : '--'}</td>
                      <td>{leg.volatility_pct !== null && leg.volatility_pct !== undefined ? `${leg.volatility_pct.toFixed(1)}%` : '--'}</td>
                      <td>{leg.total_trades}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
