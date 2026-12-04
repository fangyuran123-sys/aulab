import { useId, useMemo, useRef, useState } from 'react';
import type {
  DataSourceMapping,
  InstrumentSpec,
  LiveChartPreset,
  StrategySummary,
} from '../api/types';
import type { WorkbenchPreset } from './SweepView';

interface StrategiesGuideViewProps {
  instruments: InstrumentSpec[];
  datasources: DataSourceMapping[];
  strategies: StrategySummary[];
  onApplyToWorkbench: (preset: WorkbenchPreset) => void;
  onApplyToLive: (preset: LiveChartPreset) => void;
}

interface StrategyGuideMeta {
  principle: string;
  bestFor: string;
  caution: string;
  eaFile?: string;
  benchmark?: string;
}

interface FeaturedBenchmarkRow {
  label: string;
  strategyId: string;
  timeframe: '15m' | '1h';
  params: Record<string, number | boolean | string>;
  ret7y: string;
  dd7y: string;
  sharpe7y: string;
  ret2m: string;
  multiStart: string;
  roleTag: string;
  eaFile?: string;
}

// Verified under 10,000 USD / 0.04 lots / 0 commission + 1.5 bps slippage (XAUUSD 2019-01~2026-06 & 2026-09-22~12-02).
const FEATURED_BENCHMARKS: FeaturedBenchmarkRow[] = [
  {
    label: 'SMC 扫荡 + FVG 融合 (寻优冠军)',
    strategyId: 'builtin_smc_sweep',
    timeframe: '1h',
    params: {
      sweep_lb: 10,
      ema_fast: 15,
      ema_slow: 50,
      use_fvg: 1,
      min_gap_atr: 0.25,
      fvg_max_age: 24,
      stop_atr: 2.0,
      be_atr: 0.0,
      trail_atr: 3.5,
      atr_period: 14,
      lots: 1,
      risk_pct: 0.0,
    },
    ret7y: '+129.6%',
    dd7y: '12.8%',
    sharpe7y: '0.88',
    ret2m: '+13.2% (1h)',
    multiStart: '12/12 (100%)',
    roleTag: '长短周期全赚 · 实盘主力推荐',
    eaFile: 'AuLab_SmcSweep_XAU_1h.mq5',
  },
  {
    label: 'SMC 纯流动性扫荡 (低回撤版)',
    strategyId: 'builtin_smc_sweep',
    timeframe: '1h',
    params: {
      sweep_lb: 15,
      ema_fast: 30,
      ema_slow: 100,
      use_fvg: 0,
      min_gap_atr: 0.25,
      fvg_max_age: 24,
      stop_atr: 2.0,
      be_atr: 0.0,
      trail_atr: 5.5,
      atr_period: 14,
      lots: 1,
      risk_pct: 0.0,
    },
    ret7y: '+116.0%',
    dd7y: '12.5%',
    sharpe7y: '0.83',
    ret2m: '+20.5% (1h)',
    multiStart: '12/12 (100%)',
    roleTag: 'PF 1.96 · 最低回撤稳健型',
    eaFile: 'AuLab_SmcSweep_XAU_1h.mq5',
  },
  {
    label: 'RSRS + Keltner 双引擎 (0.04+0.04)',
    strategyId: 'builtin_rsrs_keltner_dual',
    timeframe: '1h',
    params: {
      rsrs_period: 18,
      rsrs_history: 200,
      rsrs_threshold: 0.55,
      rsrs_atr_period: 14,
      rsrs_atr_stop: 0.0,
      rsrs_lots: 4,
      keltner_period: 20,
      keltner_atr_period: 15,
      channel_mult: 2.75,
      stop_mult: 5.5,
      reentry_bars: 10,
      keltner_lots: 4,
    },
    ret7y: '+206.58%',
    dd7y: '23.58%',
    sharpe7y: '1.01',
    ret2m: '-17.57% (1h)',
    multiStart: '7.5年总榜 #1',
    roleTag: '长牛大趋势总收益最高 (需抗阶段回撤)',
    eaFile: 'AuLab_RSRS_Keltner_Dual_XAU_1h.mq5',
  },
  {
    label: 'Kalman 卡尔曼 + Hurst 状态识别',
    strategyId: 'builtin_kalman_hurst_regime',
    timeframe: '1h',
    params: {
      hurst_period: 72,
      process_noise: 0.06,
      hurst_trend: 0.50,
      hurst_mr: 0.44,
      z_trend: 0.6,
      z_mr: 0.0,
      atr_period: 14,
      stop_mult: 4.5,
      reentry_bars: 10,
      lots: 1,
      risk_pct: 0.0,
    },
    ret7y: '+119.58%',
    dd7y: '17.03%',
    sharpe7y: '0.73',
    ret2m: '+24.48% (1h)',
    multiStart: '近2月 1h #1',
    roleTag: '状态过滤强 · 震荡市少出手',
    eaFile: 'AuLab_KalmanHurst_XAU_1h.mq5',
  },
  {
    label: 'EMA200 宏观趋势 + 吊灯重入',
    strategyId: 'builtin_dual_ma_ema200',
    timeframe: '1h',
    params: {
      fast_period: 10,
      slow_period: 40,
      ema_filter_period: 200,
      reentry_lookback: 10,
      cooldown_bars: 2,
      atr_period: 14,
      chandelier_mult: 3.5,
      breakeven_atr: 1.5,
      lots: 1,
    },
    ret7y: '+91.07%',
    dd7y: '22.42%',
    sharpe7y: '0.70',
    ret2m: '+11.25% (1h)',
    multiStart: '三榜稳居前6',
    roleTag: '逻辑简洁 · 近2月 1h 回撤仅 7.07%',
    eaFile: 'AuLab_DualMa_EMA200_XAU_1h.mq5',
  },
  {
    label: '缠论中枢突破回踩 (三买/三卖)',
    strategyId: 'builtin_chan_zhongshu',
    timeframe: '1h',
    params: {
      min_bi_bars: 4,
      break_atr: 0.8,
      zs_tol_atr: 0.2,
      stop_atr: 2.0,
      trail_atr: 5.0,
      ema_filter: 0,
      atr_period: 14,
      lots: 1,
      risk_pct: 0.0,
    },
    ret7y: '+80.42%',
    dd7y: '19.60%',
    sharpe7y: '0.53',
    ret2m: '+17.19% (15m)',
    multiStart: '三维度全正',
    roleTag: '无未来函数分型中枢 · 与双引擎互补',
  },
  {
    label: '日内突破 + 宽保本 (BE=2.0/+1.0)',
    strategyId: 'builtin_intraday_breakout_atr',
    timeframe: '15m',
    params: {
      lookback: 12,
      max_trades_per_day: 1,
      close_before_min: 15,
      atr_period: 14,
      atr_stop_mult: 2.5,
      breakeven_atr: 2.0,
      breakeven_offset: 1.0,
      trail_atr: 0.0,
      lots: 1,
    },
    ret7y: '+55.71%',
    dd7y: '24.72%',
    sharpe7y: '0.44',
    ret2m: '+28.16% (15m)',
    multiStart: '近2月 15m #1',
    roleTag: '高波动日内印钞机 · 隔夜强平不过夜',
    eaFile: 'AuLab_IntradayBreakout_XAU_15m.mq5',
  },
  {
    label: 'SMC + FVG 五维评分>=55 (15m高夏普)',
    strategyId: 'builtin_smc_sweep',
    timeframe: '15m',
    params: {
      sweep_lb: 10,
      ema_fast: 15,
      ema_slow: 50,
      use_fvg: 1,
      min_gap_atr: 0.25,
      fvg_max_age: 24,
      min_fvg_score: 55,
      use_killzone: 0,
      stop_atr: 2.0,
      be_atr: 0.0,
      trail_atr: 3.5,
      atr_period: 14,
      lots: 1,
      risk_pct: 0.0,
    },
    ret7y: '+119.5% (1h)',
    dd7y: '15.1% (1h)',
    sharpe7y: '0.86 (1h)',
    ret2m: '+21.67% (15m)',
    multiStart: '12/12 (100%)',
    roleTag: '15m 五维评分过滤 · 夏普 2.93',
    eaFile: 'AuLab_SmcSweep_XAU_1h.mq5',
  },
  {
    label: 'ADX 状态切换 · 纯趋势突破腿 (#9)',
    strategyId: 'builtin_adx_regime_dual',
    timeframe: '1h',
    params: {
      adx_period: 14,
      adx_mr_max: 20.0,
      adx_trend_min: 25.0,
      di_diff_min: 5.0,
      ema_period: 50,
      donchian_period: 30,
      z_period: 20,
      z_entry: 2.4,
      z_exit: 0.3,
      atr_period: 14,
      mr_stop_atr: 2.0,
      mr_trail_atr: 1.5,
      trend_trail_atr: 5.5,
      max_hold_bars: 36,
      mr_lots: 0,
      trend_lots: 1,
    },
    ret7y: '+101.06%',
    dd7y: '14.85%',
    sharpe7y: '0.82',
    ret2m: '-2.30% (1h)',
    multiStart: '12/12 (100%)',
    roleTag: '低回撤纯趋势腿 · 12起点全正',
    eaFile: 'AuLab_AdxRegimeDual_XAU_1h.mq5',
  },
];

const STRATEGY_GUIDES: Record<string, StrategyGuideMeta> = {
  builtin_coppock_symmetric_trend: {
    principle:
      '将 ROC(14) 与 ROC(11) 相加后做 WMA(10)，零轴穿越确定多空方向；仅在收盘价与 EMA(150) 同侧时入场，配 2.5 倍 ATR 初始保护、5 倍 ATR 吊灯和 0.25% ATR 风险预算。',
    bestFor:
      '1h 黄金中线趋势动量；Alpha Gate 双通道通过，Sharpe 0.991、收益回撤比 8.03、Top3 最大相关性 0.439。',
    caution: '近期 OOS 为 23 笔；13/10 与 15/12 的邻近 ROC 周期也通过 gate。',
    benchmark:
      'Alpha Gate · 2020-01~2026-06：收益 +109.12% · MDD 13.58% · PF 1.34 · 6/7 正收益年 · OOS +1.29% / PF 1.24',
  },
  builtin_regression_trend_quality: {
    principle:
      '对最近 30 根收盘价拟合线性回归，仅在 R²≥0.30 且回归斜率超过 0.01 ATR/根时顺势入场，并由 EMA(150) 过滤多空方向；使用 2.5 倍 ATR 初始保护、4.5 倍 ATR 吊灯和 0.25% ATR 风险预算。',
    bestFor:
      '1h 黄金趋势质量筛选；Alpha Gate 低相关互补通道通过，Sharpe 0.511、收益回撤比 2.11、Top3 最大相关性 0.462。',
    caution: '近期 OOS 为 25 笔；25、30、35 根回归窗口均通过 gate。',
    benchmark:
      'Alpha Gate · 2020-01~2026-06：收益 +43.81% · MDD 20.80% · PF 1.15 · 6/7 正收益年 · OOS +2.43% / PF 1.51',
  },
  builtin_dpo_macro_swing: {
    principle:
      'DPO=收盘价−滞后 11 根的 SMA(20)，零轴穿越且价格处于 EMA(150) 同侧时入场；价格反穿 EMA(150) 或 5 倍 ATR 吊灯触发时退出，并按 0.25% ATR 风险预算定仓。',
    bestFor:
      '1h 黄金去趋势摆动；Alpha Gate 双通道通过，Sharpe 0.807、收益回撤比 5.04、Top3 最大相关性 0.469。',
    caution: '近期 OOS 为 17 笔；5 与 6 倍 ATR 吊灯均通过 gate，继续观察样本外表现。',
    benchmark:
      'Alpha Gate · 2020-01~2026-06：收益 +86.11% · MDD 17.10% · PF 1.39 · 6/7 正收益年 · OOS +0.98% / PF 1.20',
  },
  builtin_cci_macro_trend: {
    principle:
      'CCI(20) 上穿 +100 或下穿 -100 识别商品动量，且价格须处于 EMA(150) 同侧；CCI 回穿零轴或 5 倍 ATR 吊灯触发时退出，并按 0.25% ATR 风险预算定仓。',
    bestFor: '1h 黄金通道外的振荡器动量；Alpha Gate 夏普 0.721、收益回撤比 3.28、Top3 最大相关性 0.472。',
    caution: '近期 OOS 为 25 笔；风险预算不足一手时不会开仓。',
    benchmark:
      'Alpha Gate · 2020-01~2026-06：收益 +61.60% · MDD 18.79% · PF 1.19 · 5/7 正收益年 · OOS +2.50% / PF 1.52',
  },
  builtin_supertrend_state_break: {
    principle:
      '根据 ATR(14) 的 3 倍边界维护 Supertrend 方向状态，收盘突破前一根边界时切换多空；采用 2.5 倍 ATR 初始保护、5 倍 ATR 吊灯追踪和 0.25% ATR 风险预算。',
    bestFor: '1h 黄金波动状态突破；Alpha Gate 夏普 0.728、收益回撤比 2.83、Top3 最大相关性 0.407。',
    caution: '近期 OOS 为 15 笔；风险预算不足一手时不会开仓。',
    benchmark:
      'Alpha Gate · 2020-01~2026-06：收益 +61.06% · MDD 21.61% · PF 1.32 · 5/7 正收益年 · OOS +3.72% / PF 1.86',
  },
  builtin_awesome_oscillator_trend: {
    principle:
      'Awesome Oscillator(5,34) 由中间价的快慢均线差计算，零轴交叉触发多空信号；EMA(150) 过滤方向，设 2.5 倍 ATR 初始保护、4.5 倍 ATR 吊灯追踪，并按 0.25% ATR 风险预算定仓。',
    bestFor: '1h 黄金中线动量转向；Alpha Gate 夏普 0.895、收益回撤比 4.89、Top3 最大相关性 0.440。',
    caution: '近期 OOS 共 20 笔，净收益 +0.42%、PF 1.09，优势较薄；持续观察成本和样本外表现。风险预算不足一手时不会开仓。',
    benchmark:
      'Alpha Gate · 2020-01~2026-06：收益 +86.65% · MDD 17.73% · PF 1.39 · 5/7 正收益年 · OOS +0.42% / PF 1.09',
  },
  builtin_adaptive_regime_trend: {
    principle:
      '以 KAMA 自适应均线变化超过滚动标准差阈值判定方向，用 EMA(200) 区分宏观多空状态，并按 ATR 风险预算计算持仓手数；出场使用收盘确认的吊灯止损与重入冷却。',
    bestFor: '1h 黄金波段趋势；Alpha Gate 全样本 Sharpe 0.884，OOS 净收益 +1.06%。',
    caution:
      '与 RSRS 基准日收益相关性为 0.562，高于 0.55；通过组合 Sharpe 提升 +0.032 满足 gate 第五关。风险预算不足一手时不会开仓。',
    benchmark:
      'Alpha Gate · 2020-01~2026-06：收益 +125.15% · MDD 16.45% · PF 1.39 · 6/7 正收益年 · OOS PF 1.18',
  },
  builtin_session_risk_momentum: {
    principle:
      '只在 UTC 07:00–16:00 伦敦至纽约主力流动时段交易前 12 根高低点突破；用 EMA(120) 斜率确认方向、ATR 吊灯追踪，并以 ATR 风险预算调整仓位。',
    bestFor: '1h 黄金欧美时段趋势延续；Alpha Gate 全样本 Sharpe 0.806，最大基准相关性 0.493。',
    caution: '交易窗口按 UTC 小时判断，输入 Bar 时间戳须已统一为 UTC；风险预算不足一手时不会开仓。',
    benchmark:
      'Alpha Gate · 2020-01~2026-06：收益 +83.68% · MDD 19.05% · PF 1.33 · 5/7 正收益年 · OOS +2.38% / PF 1.71',
  },
  builtin_vortex_risk_expansion: {
    principle:
      'Vortex VI+ / VI- 衡量相邻 Bar 高低点的方向流，只在涡流差上穿门槛、短 ATR 达到长 ATR 的扩张过滤且价格处于宏观 EMA 同侧时入场；用 ATR 硬止损、吊灯追踪和风险预算定仓。',
    bestFor: '1h 黄金方向流与波动扩张共振；Alpha Gate 全样本 Sharpe 0.693，最大基准相关性 0.472。',
    caution: '波动收缩时不新开仓；OOS 笔数较少（15 笔），继续观察样本外表现。风险预算不足一手时不会开仓。',
    benchmark:
      'Alpha Gate · 2020-01~2026-06：收益 +66.69% · MDD 17.14% · PF 1.27 · 6/7 正收益年 · OOS +3.28% / PF 1.99',
  },
  builtin_smc_sweep: {
    principle:
      '顺着 EMA 快慢线趋势偏置，捕捉盘中刺穿前 N 根高低点（扫荡散户止损）后实体强势收回的反转 K 线；开启 FVG 融合后采用五维量化评分模型（缺口/ATR 宽度、推动实体占比、顺势度、折溢价区+OB/扫荡共振、新鲜度）筛选高分缺口，并支持黄金核心流动时段（Killzones）过滤。',
    bestFor: '1h 黄金全天候趋势与洗盘后延续行情；开启 FVG 五维评分>=55 后在 15m 短周期表现同样突出。',
    caution: '1h 长周期建议保持 use_killzone=0；15m 小周期开启 min_fvg_score=55 可显著改善胜率与回撤。',
    eaFile: 'AuLab_SmcSweep_XAU_1h.mq5',
    benchmark: '7.5Y 1h +129.25% (FVG) / +115.71% (纯扫荡) · 近2月 15m 评分>=55 +21.67% (夏普 2.93)',
  },
  builtin_adx_regime_dual: {
    principle:
      '基于 ADX 与 DI 差值切换震荡与趋势环境并拆分为两条独立虚拟子腿：ADX 低位震荡期以 Z-score 偏离做均值回归（配 ATR 追踪与时间止损），ADX 高位趋势期顺 EMA 用唐奇安通道突破跟随（配 ATR 吊灯），两条腿汇总为净持仓统一下单。',
    bestFor: '1h 长周期趋势稳健跟踪（推荐设 mr_lots=0 纯趋势腿），或 15m 震荡行情下开启双腿配合。',
    caution: '黄金长周期牛市下逆势均值回归腿期望为负，长线挂机建议设 mr_lots=0 仅保留趋势腿（或维持默认 z_entry=2.4）。',
    eaFile: 'AuLab_AdxRegimeDual_XAU_1h.mq5',
    benchmark: '7.5Y 1h 双腿调优 +66.24% (12/12) · 纯趋势腿 +101.06% (dd 14.85%, 12/12)',
  },
  builtin_rsrs_keltner_dual: {
    principle:
      '将 RSRS（阻力支撑相对强度回归斜率，偏左侧动量择时）与 Keltner 通道突破（偏右侧趋势确认）在同一个 Netting 账户中以 0.04 + 0.04 净持仓叠加运行，方向一致时加仓至 0.08，方向相反时自动净额对冲成空仓。',
    bestFor: '跨牛熊多年的长期全自动挂机配置，7.5 年总收益与夏普全场第一。',
    caution: '遇到剧烈 V 型来回扫盘的 1~2 个月阶段（如近两个月）可能产生 20%~30% 回撤，建议按本金承受度调低单引擎手数。',
    eaFile: 'AuLab_RSRS_Keltner_Dual_XAU_1h.mq5',
    benchmark: '7.5Y 1h +206.58% · 夏普 1.01 · 最大回撤 23.58%',
  },
  builtin_kalman_hurst_regime: {
    principle:
      '用二维卡尔曼滤波实时分离黄金趋势水平与速度，同时用滚动重标极差法（Hurst 指数 >= 0.50）实时判定市场是否处于强持续趋势状态，只在趋势体制成立时顺势进场并用吊灯追踪。',
    bestFor: '兼顾长周期趋势与避开无序窄幅震荡市，近年及近期 1h 表现极佳。',
    caution: '15m 级别噪音偏高会让 Hurst 切换变慢，建议优先使用 1h 周期。',
    eaFile: 'AuLab_KalmanHurst_XAU_1h.mq5',
    benchmark: '7.5Y 1h +119.58% (dd 17.03%) · 近2月 1h #1 (+24.48%, 夏普 3.24)',
  },
  builtin_dual_ma_ema200: {
    principle:
      '在 EMA200 宏观牛熊分界线过滤下做快慢均线交叉，配合 ATR 吊灯追踪出场；被吊灯洗下车后若宏观趋势未变，允许突破近期 N 根高低点同向二次重入，弥补传统均线错过主升浪中后段的缺陷。',
    bestFor: '希望逻辑简单可解释、回撤可控且长期稳健运行的 1h 趋势交易者。',
    caution: '大震荡箱体内会出现连续试错小损；保持 cooldown_bars >= 2 可减少频繁重入损耗。',
    eaFile: 'AuLab_DualMa_EMA200_XAU_1h.mq5',
    benchmark: '7.5Y 1h +91.07% (夏普 0.70) · 近2月 1h 回撤仅 7.07%',
  },
  builtin_chan_zhongshu: {
    principle:
      '严格无未来函数、按收盘逐根推进的缠论结构实现：先合并 K 线包含关系并确认顶底分型与笔，再用连续三笔重叠区间客观画出中枢 [ZD, ZG]；放量脱离中枢后回踩不破边界形成反分型时触发三买/三卖。',
    bestFor: '结构派交易者用来抓突破回踩确认点，与右侧突破型策略（如 Keltner/RSRS）形成明显互补。',
    caution: '2022 年宽幅假突破年份会小幅磨损；由于每个中枢仅触发一次，出手频率中等偏低。',
    benchmark: '7.5Y 1h +80.42% (dd 19.60%) · 近2月 15m +17.19% / 1h +10.64%',
  },
  builtin_intraday_breakout_atr: {
    principle:
      '在交易时段内监控前 12 根 15m 高低点通道突破，每日严格限制最多开仓 1 次，初始 2.5×ATR 动态止损；不设固定止盈，浮盈超 2×ATR 后把止损抬高到成本价+1.0 点差缓冲（BE=2.0/+1.0），一直拿到美东 17:00 收盘前强平不过夜。',
    bestFor: '高波动、单日经常走出 50~150 美金单边的阶段（近两个月 15m 夏普高达 4.11），且绝不留隔夜跳空风险。',
    caution: '平淡窄幅震荡市里胜率会阶段性下滑；不能开紧移动止损（Trail > 0 会严重砍掉全天大波段利润）。',
    eaFile: 'AuLab_IntradayBreakout_XAU_15m.mq5',
    benchmark: '近2月 15m #1 (+28.16%, 夏普 4.11, dd 6.04%) · 7.5Y 1h +55.71%',
  },
  builtin_llt_trend: {
    principle:
      '采用广发证券经典二阶 IIR 低延迟趋势滤波器（LLT），在保持平滑性的同时把均线相位滞后压到最低，通过 LLT 自身斜率拐头与 ATR 吊灯止损捕捉趋势启动与反转。',
    bestFor: '1h 级别需要更快响应趋势拐点的波段行情。',
    caution: '15m 级别噪音较重会导致拐头信号过多、收益转负，请勿直接用于 15m 裸奔。',
    benchmark: '7.5Y 1h +104.41% (dd 19.73%, 夏普 0.68)',
  },
  builtin_rsrs_timing: {
    principle:
      '对过去 N 根 K 线最高价与最低价做滚动 OLS 线性回归提取斜率，再与过去 200 根斜率序列做 Z-Score 标准化并乘以拟合优度 R² 加权，量化市场支撑/阻力相对强弱变化进行多空择时。',
    bestFor: '1h 大级别波段择时，尤其与右侧 Keltner 搭配组成双引擎时效果最佳。',
    caution: '属于偏左侧回归模型，单独使用时若关闭 ATR 硬止损在极端单边反转中回撤较大。',
    eaFile: 'AuLab_RSRS_XAU_1h.mq5',
    benchmark: '7.5Y 1h +77.47% (夏普 0.57, PF 1.52)',
  },
  builtin_keltner_breakout: {
    principle:
      '以中线 SMA 加减 ATR 通道作为波动率自适应突破轨，收盘突破上/下轨顺势进场，并用高倍 ATR 吊灯跟踪出场；止损后设置冷却期并要求再破前期极值才重入。',
    bestFor: '1h 单边趋势明显、需要过滤小级别毛刺的中长线趋势跟随。',
    caution: '单独运行在长周期内表现中规中矩，更推荐与 RSRS 组合成双引擎。',
    eaFile: 'AuLab_Keltner_XAU_1h.mq5',
    benchmark: '7.5Y 1h +53.67% (dd 27.42%)',
  },
  builtin_dual_ma_chandelier_reentry: {
    principle:
      '经典双均线交叉配合 ATR 吊灯止盈，在吊灯出场后引入顺势二次重入机制，当价格在均线方向依然正确的情况下突破近期高低点时重新上车。',
    bestFor: '1h 级别延续型趋势行情，比纯双均线吊灯更能拿住二段主升浪。',
    caution: '无宏观 EMA200 过滤时在逆势反弹中重入次数偏多。',
    benchmark: '7.5Y 1h +68.64% (夏普 0.56)',
  },
  builtin_dual_ma_atr: {
    principle:
      '快慢 EMA 金叉做多、死叉做空，搭配固定倍数的 ATR 动态止损控制单笔最大风险。适合作为对比基准和学习模板。',
    bestFor: '验证基础趋势与交易成本敏感度的对照组策略。',
    caution: '没有宏观趋势过滤和移动追踪，长期震荡市损耗较大。',
    benchmark: '7.5Y 1h +61.81% (夏普 0.43)',
  },
  builtin_dual_ma_chandelier: {
    principle:
      '快慢均线交叉入场，采用基于收盘极值回撤的 ATR 吊灯追踪止损代替固定止盈，止损后等待下一次均线反向交叉再交易。',
    bestFor: '回撤极度保守、宁可少赚也不频繁交易的 1h 趋势对照组。',
    caution: '吊灯洗下车后往往需要等很久才能等来下一次交叉，容易踏空半程大趋势。',
    benchmark: '7.5Y 1h +16.11% (dd 16.09%)',
  },
  builtin_dual_ma_split_exit: {
    principle:
      '快慢均线交叉建仓后，要求连续多根 K 线收盘站上/跌破均线才分批或确认离场，意在过滤单根假穿线。',
    bestFor: '研究均线过滤假穿效果的实验策略。',
    caution: '长周期实测趋近保本（7.5Y +0.67%），整体效率偏低。',
  },
  builtin_intraday_orb: {
    principle:
      '记录每个交易日开盘窗口的价格区间，在突破开盘区间上下沿时顺势入场，配合 ATR 保护并在收盘前平仓。',
    bestFor: '亚欧盘转欧美盘开盘瞬间放量突破的日内交易日。',
    caution: '黄金流动性切换时段假突破频繁，长周期表现弱于带 12 根滚动通道的 `builtin_intraday_breakout_atr`。',
  },
  builtin_intraday_breakout: {
    principle:
      '早期版本日内时段突破模板，在日内区间突破后持仓至每日尾盘强平，缺少每日开仓次数上限与保本控制。',
    bestFor: '仅作为日内突破基础原型，实盘请优先使用增强版 `builtin_intraday_breakout_atr`。',
    caution: '缺少每日限次控制时在震荡日容易反复扫损。',
  },
  builtin_turtle_breakout: {
    principle:
      '经典海龟唐奇安 20 周期突破入场、10/15 周期反向通道离场，支持按账户权益百分比动态计算手数与每 0.5×ATR 金字塔加仓至多 4 单位。',
    bestFor: '极少数超级单边大趋势的暴力复利展示。',
    caution: '⚠️ 默认 1% 动态加仓在 7.5 年黄金长测中最大回撤高达 98%，实盘小资金切勿直接使用默认动态重仓参数！',
  },
  builtin_kama_chandelier: {
    principle:
      '使用 Kaufman 自适应均线（KAMA），根据价格效率比（ER）自动调节均线灵敏度，震荡时走平、趋势时提速，结合 ATR 吊灯止损。',
    bestFor: '需要动态按权益风控（risk_pct）运行的多品种趋势测试。',
    caution: '默认配置依赖动态风控仓位计算；若直接将 risk_pct 强行置 0 且未配固定手数参数时不会下单。',
  },
  builtin_rsi_bb_reversion: {
    principle:
      '在 EMA 趋势过滤范围内寻找布林带极端偏离且 RSI 进入超买/超卖区的回归机会，按固定 ATR 比例设止盈止损，做高胜率短线均值回归。',
    bestFor: '近两个月 15m 局部震荡（回撤仅 3.45%）。',
    caution: '黄金长期偏向强趋势，7.5 年长测呈现负收益（-12.90%），不适合无人工干预长期挂机。',
  },
  builtin_bollinger_reversion: {
    principle:
      '纯粹跌破布林下轨做多、突破上轨做空，回归中轨平仓的无趋势过滤均值回归策略。',
    bestFor: '教学演示“为什么纯逆势回归策略在黄金单边行情里会爆亏”。',
    caution: '⚠️ 7.5 年回测亏损 -93.25%，严禁用于实盘。',
  },
  builtin_safe_martingale: {
    principle:
      '改良网格/马丁策略：限制最大加仓层数与硬止损熔断，结合布林偏离与顺势过滤加码摊低均价。',
    bestFor: '短期震荡市高胜率展示（近2月 15m +12.24%）。',
    caution: '⚠️ 7.5 年长周期触发多次大单边熔断累计亏损 -84.10%，逆势加仓机制在黄金极端行情下风险极高，不建议实盘挂机。',
  },
  builtin_hawkes_exhaustion: {
    principle:
      '用离散时间 Hawkes 自激发过程对 ATR 归一化短时急跌/急涨冲击做指数衰减累加；在 EMA 快慢线大势方向一致的前提下，捕捉逆势踩踏强度突破阈值且刺破前 N 根高低点后的阳/阴线收回买点，用结构止损与 ATR 吊灯拿住波段。',
    bestFor: '1h 黄金大势延续期间抓高强度洗盘扫损回踩（7.5Y 后 30% OOS +84.99%, 夏普 1.28）。',
    caution: '切勿关闭顺势 EMA 快慢线过滤去裸接飞刀；高阈值（intensity_thr>=1.1）出手频率较低但盈亏比出色。',
    eaFile: 'AuLab_HawkesSweep_XAU_1h.mq5',
  },
  builtin_rough_vol_hjb: {
    principle:
      '用快慢双尺度已实现波动率比值衡量波动率聚类状态，结合价格效率比（ER）与双 EMA 过滤震荡盘整市，再用借鉴 HJB 库存控制理论的时间+方差双衰减吊灯出场（随持仓时长与实时方差逐步收紧止损并清理僵持单）。',
    bestFor: '1h 黄金趋势行情控制回撤、避免僵持单磨耗（7.5Y IS +11.04% dd 10.85%, OOS +52.90% dd 15.34%）。',
    caution: 'er_min 建议维持在 0.30~0.36 区间以避开无序盘整；吊灯时间衰减不宜过快（time_decay_rate ~ 0.01）。',
  },
  builtin_kobe_7in1: {
    principle:
      '100% 精确复刻“机器人 v4.1 多/空”三线同向亮灯逻辑：四合1 为 BB(21, 1.0) 轨外突破 + ATR(5) 阶梯跟踪（轨内走平）；四合2 为开源 Range Filter(20, 3.5)；四合3 为 DonovanWall 开源 Range Filter [DW](14, 2.618, Average Filter Changes Cond_EMA=2)；当三条趋势线方向首次同时转多或转空时触发做多/做空，并默认内置 100% 原版红/蓝「损xxxx」止损线。',
    bestFor: '趋势共振验证与对比评测，支持在策略工作台和参数寻优中测试原版红/蓝止损线及叠加 EMA60 过滤的效果。',
    caution: '默认模式已内置原版红/蓝止损线，6.5 年 1h 同口径打擂位居中游，适合作为对比基准或辅助信号参考。',
    eaFile: '小科比7合1.mq5',
    benchmark: '6.5Y 1h +14.27% (dd 7.26%, 夏普 0.36) · CSV 30m 信号 129/129 & 红/蓝止损 40/40 零误差',
  },
  builtin_vortex_vol_expansion: {
    principle:
      '用经典 Vortex 涡流指标（VI+ / VI-）衡量相邻 K 线高低点跨度的净方向流，当涡流差突破阈值、短/长 ATR 比值确认波动率扩张且价格顺应宏观 EMA(150) 方向时建仓，配合初始 ATR 硬止损与宽幅吊灯追踪持仓。',
    bestFor: '1h 黄金全天候长周期趋势捕获（2020–2026 连续 7/7 年全正收益，近 2 月样本外 OOS +2.66%）。',
    caution: '属于顺势扩张型策略，低波盘整期信号频率偏低，建议与其他低相关策略组合分散波动。',
    eaFile: 'AuLab_VortexVol_XAU_1h.mq5',
    benchmark: '6.5Y 1h +21.77% (dd 5.68%, 夏普 0.69, PF 1.36, 7/7年全正) · 近期 OOS +2.66%',
  },
  builtin_gold_skew_cta: {
    principle:
      '利用黄金避险资产天然的「长牛慢涨、急跌快抽」非对称偏度结构：多头采用更快突破周期（20h）与更宽吊灯追踪（6.2 ATR）吃满主升浪；空头提高破位门槛（55h）并收紧止损与追踪，同时以短/长 ATR 比值过滤极端死水与尖刺行情。',
    bestFor: '1h 黄金中长线趋势跟踪与多头主升浪捕捉（6.5 年 6/7 年正收益，PF 1.43）。',
    caution: '空头入场门槛故意高于多头，在持续单边熊市中会比对称趋势策略反应略慢，但显著减少震荡反抽磨损。',
    benchmark: '6.5Y 1h +21.88% (dd 5.78%, 夏普 0.68, PF 1.43, 6/7年正收益)',
  },
  builtin_london_ny_momentum: {
    principle:
      '只在全球黄金流动性最集中的伦敦开盘至纽约主力时段（UTC 07:00–16:00）触发 N 根突破信号，主动避开亚盘低波假突破；叠加宏观 EMA(120) 斜率过滤并用宽幅 ATR 吊灯让盈利头寸跨日延续。',
    bestFor: '1h 黄金欧美主力时段趋势延续（6.5 年收益回撤比 3.68x，近期 OOS +2.04% PF 1.63）。',
    caution: '请确保数据源时间戳已正确标准化为 UTC，否则时段窗口会发生偏移。',
    eaFile: 'AuLab_LondonNyMomentum_XAU_1h.mq5',
    benchmark: '6.5Y 1h +20.72% (dd 5.64%, 夏普 0.66, PF 1.36) · 近期 OOS +2.04%',
  },
  builtin_rolling_vwap_band: {
    principle:
      '计算滚动 4 日（96 根 1h）机构成交量加权均价（Rolling VWAP）及成交量加权标准差成本带，消除自然周锚定周一重置跳空；当价格随 VWAP 抬升有效突破成本带上沿且顺应 EMA(200) 时建仓，用 ATR 吊灯保护波段收益。',
    bestFor: '1h 黄金机构成本带趋势突破（2020–2026 连续 7/7 年全正收益，前 6 年稳健贡献 +13.4%）。',
    caution: '依赖 K 线成交量字段加权；若部分 OTC 报价源成交量极小，策略会自动平滑降级为等权典型价均线。',
    benchmark: '6.5Y 1h +18.67% (dd 6.69%, 夏普 0.59, PF 1.31, 7/7年全正)',
  },
  builtin_clv_pressure_flow: {
    principle:
      '逐根计算蜡烛收盘位置值 CLV = ((C-L)-(H-C))/(H-L) 并按 ATR 标准化振幅加权平滑，量化盘口主动买盘/卖盘净推动力；当净买压流突破阈值且顺应宏观 EMA(150) 时入场，采用收盘确认式 ATR 吊灯避开盘中插针假扫损。',
    bestFor: '1h 黄金微观买压动量启动捕捉，与传统均线/通道指标原理互补（PF 1.33）。',
    caution: '采用收盘确认止损可有效避开插针洗盘，但在极端跳空行情下实际出场价可能略低于止损线。',
    benchmark: '6.5Y 1h +19.36% (dd 7.97%, 夏普 0.58, PF 1.33)',
  },
  builtin_range_filter_pullback: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · S级总榜第 1 · 剥离「小科比7合1」冗余包装并完成 IS/OOS 防过拟合高原寻优的专业重构版：以 Range Filter(14,4.25) + EMA(150) 锚定主趋势方向，摒弃滞后追高，等待价格回踩触碰动态阶梯支撑/阻力带（BB-ATR / Range Filter ± 0.5 ATR）并收阳/收阴企稳后右侧入场，配 0.25%/ATR 动态风控定仓与 4.5 ATR 收盘吊灯追踪止盈。',
    bestFor:
      '1h 黄金全天候趋势中段回踩接力（2020–2026 连续 7/7 年全正收益，前6年 +107.5%，最大回撤仅 11.2%，收益回撤比 12.44x 全库第 1，21点邻域 100% DUAL_PASS，与 Top 3 组合等风险 ΔSharpe +0.063）。',
    caution: '极端单边逼空不回踩时可能踏空，属于「放弃追高、换取高盈亏比与低回撤」的典型右侧回踩框架。',
    eaFile: 'AuLab_RangeFilterPullback_XAU_1h.mq5',
    benchmark: '🚀 S级总榜#1 · DUAL_PASS · 6.5Y 1h +139.8% (dd 11.2%, 夏普 1.14, RM 12.44x, PF 1.50, 7/7年全正) · OOS +1.45% (PF 1.28)',
  },
  builtin_weekly_twap_retest: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 零参数寻优天然裸跑 · 取材自 TradingView 开源周度锚定价值思想并针对无成交量现货/OTC 黄金做纯 OHLC 时间加权均价（Weekly TWAP）改造：按交易日 ISO 自然周重置累计典型价均值，当本周 TWAP 相对上周最终 TWAP 抬升（或下移）且价格回踩触碰本周 TWAP 后收于其上方（或下方）企稳，右侧入场并配 0.25%/ATR 动态定仓与 5.0 ATR 收盘吊灯追踪止盈。',
    bestFor:
      '1h 黄金跨周机构价值区回踩趋势（核心默认参数零寻优即过 Alpha Gate，与 Top 3 动量策略最大相关性仅 0.582，等风险加入组合带来 ΔSharpe +0.048；12 起点检验 12/12 全正）。',
    caution: '依赖准确的交易日/自然周边界切换（默认按纽约 17:00 切交易日）；在跨周窄幅横盘区间内周度 TWAP 与上周基准接近时会触发短暂来回试探。',
    eaFile: 'AuLab_WeeklyTwap_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 零寻优默认参数 · 6.5Y 1h +103.6% (dd 18.6%, 夏普 1.02, RM 5.56x, PF 1.50, 6/7年正) · OOS +0.12% (PF 1.03)',
  },
};

const CATEGORIES = ['全部', '趋势跟踪', '日内突破', '均值回归'] as const;

function eaDownloadUrl(filename: string): string {
  return `/api/ea/download/${encodeURIComponent(filename)}?mode=netting`;
}

export function StrategiesGuideView({
  instruments,
  datasources,
  strategies,
  onApplyToWorkbench,
  onApplyToLive,
}: StrategiesGuideViewProps) {
  const [searchQuery, setSearchQuery] = useState('');
  const [categoryFilter, setCategoryFilter] = useState<(typeof CATEGORIES)[number]>('全部');
  const [onlyWithEa, setOnlyWithEa] = useState(false);
  const [allExpanded, setAllExpanded] = useState(false);
  const listSectionRef = useRef<HTMLElement | null>(null);
  const captionId = useId();

  const filteredStrategies = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return strategies.filter((s) => {
      if (categoryFilter !== '全部' && s.category !== categoryFilter) return false;
      const guide = STRATEGY_GUIDES[s.id];
      if (onlyWithEa && !guide?.eaFile) return false;
      if (!q) return true;
      const hay = [
        s.id,
        s.name,
        s.category,
        s.description,
        guide?.principle ?? '',
        guide?.bestFor ?? '',
        guide?.eaFile ?? '',
      ]
        .join(' ')
        .toLowerCase();
      return hay.includes(q);
    });
  }, [strategies, categoryFilter, onlyWithEa, searchQuery]);

  function buildWorkbenchPreset(
    strategyId: string,
    timeframe: WorkbenchPreset['timeframe'],
    params: Record<string, number | boolean | string>,
  ): WorkbenchPreset {
    const xauSpec = instruments.find((i) => i.code === 'XAU');
    const xauDs =
      datasources.find((d) => d.instrument === 'XAU' && d.source_timeframe === '1m') ??
      datasources.find((d) => d.instrument === 'XAU') ??
      datasources[0];
    const now = new Date();
    const end = now.toISOString().slice(0, 10);
    const start = new Date(now.getTime() - 65 * 86400 * 1000).toISOString().slice(0, 10);
    return {
      strategy_id: strategyId,
      instrument: 'XAU',
      datasource_id: xauDs?.id ?? 'xau-market-1m',
      contract_mode: 'single',
      contract: 'XAUUSD.OTC',
      roll_adjust: 'backward_additive',
      timeframe,
      start_date: start,
      end_date: end,
      params,
      cost: {
        initial_capital: 10000,
        margin_mode: 'rate',
        margin_rate: xauSpec?.default_cost.margin_rate ?? 0.05,
        fixed_margin: 0,
        contract_size: strategyId === 'builtin_rsrs_keltner_dual' ? 1 : 4,
        commission_mode: 'ratio',
        commission_value: 0,
        slippage_mode: 'bps',
        slippage_value: 1.5,
      },
    };
  }

  function handleToggleAll() {
    const next = !allExpanded;
    setAllExpanded(next);
    if (listSectionRef.current) {
      const nodes = listSectionRef.current.querySelectorAll<HTMLDetailsElement>('details.guide-disclosure');
      nodes.forEach((d) => {
        d.open = next;
      });
    }
  }

  function syncToggleAllState() {
    if (!listSectionRef.current) return;
    const nodes = Array.from(
      listSectionRef.current.querySelectorAll<HTMLDetailsElement>('details.guide-disclosure'),
    );
    if (nodes.length === 0) return;
    setAllExpanded(nodes.every((d) => d.open));
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'flex-start',
            flexWrap: 'wrap',
            gap: 10,
          }}
        >
          <div>
            <h1 style={{ margin: 0, fontSize: 18 }}>策略介绍与实盘选型指南</h1>
            <p style={{ margin: '4px 0 0', fontSize: 13, color: 'var(--muted)' }}>
              汇集 AuLab 全部 {strategies.length} 个策略的原理拆解、长短周期实测表现与对应 MT5 EA，点击按钮可直接带参数跳转到回测或实时盯盘。
            </p>
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <span className="badge">统一口径: $10,000 本金 · 0.04 手</span>
            <span className="badge">0 手续费 + 1.5 bps 滑点</span>
          </div>
        </div>

        <div
          tabIndex={0}
          role="region"
          aria-labelledby={captionId}
          className="table-wrapper guide-table-wrapper"
        >
          <table>
            <caption
              id={captionId}
              style={{
                textAlign: 'left',
                padding: '8px 10px',
                fontSize: 12,
                fontWeight: 600,
                color: 'var(--muted)',
                background: 'var(--surface-alt)',
                borderBottom: '1px solid var(--border)',
              }}
            >
              实盘重点策略 7.5 年长周期（2019–2026 Dukascopy 1h）与近 2 月实盘对照表
            </caption>
            <thead>
              <tr>
                <th>策略 / 版本</th>
                <th>周期</th>
                <th>7.5年收益</th>
                <th>7.5年回撤</th>
                <th>7.5年夏普</th>
                <th>近2月实测</th>
                <th>多起点 / 排位</th>
                <th>对应 MT5 EA</th>
                <th>适用与操作</th>
              </tr>
            </thead>
            <tbody>
              {FEATURED_BENCHMARKS.map((row) => (
                <tr key={row.label}>
                  <th>{row.label}</th>
                  <td>
                    <span className="badge">{row.timeframe}</span>
                  </td>
                  <td className={row.ret7y.startsWith('+') ? 'pos' : 'neg'} style={{ fontWeight: 600 }}>
                    {row.ret7y}
                  </td>
                  <td>{row.dd7y}</td>
                  <td>{row.sharpe7y}</td>
                  <td className={row.ret2m.startsWith('+') ? 'pos' : 'neg'}>{row.ret2m}</td>
                  <td>{row.multiStart}</td>
                  <td style={{ fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 12 }}>
                    {row.eaFile ? (
                      <a
                        href={eaDownloadUrl(row.eaFile)}
                        download={row.eaFile}
                        className="btn"
                        style={{ padding: '3px 8px', fontSize: 12, textDecoration: 'none' }}
                        title={`下载 ${row.eaFile}`}
                      >
                        下载 {row.eaFile}
                      </a>
                    ) : (
                      '仅平台回测'
                    )}
                  </td>
                  <td>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                      <span style={{ fontSize: 12, color: 'var(--muted)' }}>{row.roleTag}</span>
                      <button
                        type="button"
                        className="btn"
                        style={{ padding: '3px 8px', fontSize: 12 }}
                        onClick={() =>
                          onApplyToWorkbench(
                            buildWorkbenchPreset(row.strategyId, row.timeframe, row.params),
                          )
                        }
                      >
                        去回测
                      </button>
                      <button
                        type="button"
                        className="btn btn-primary"
                        style={{ padding: '3px 8px', fontSize: 12 }}
                        onClick={() =>
                          onApplyToLive({
                            strategy_id: row.strategyId,
                            timeframe: row.timeframe,
                            params: row.params,
                          })
                        }
                      >
                        看盘
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section
        className="card"
        ref={listSectionRef}
        style={{ display: 'flex', flexDirection: 'column', gap: 12 }}
      >
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 10,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <h2 style={{ margin: 0, fontSize: 16 }}>全量策略百科 ({filteredStrategies.length})</h2>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }} role="group" aria-label="策略分类筛选">
              {CATEGORIES.map((cat) => (
                <button
                  key={cat}
                  type="button"
                  className={categoryFilter === cat ? 'btn btn-primary' : 'btn'}
                  style={{ padding: '4px 10px', fontSize: 12 }}
                  aria-pressed={categoryFilter === cat}
                  onClick={() => setCategoryFilter(cat)}
                >
                  {cat}
                </button>
              ))}
              <button
                type="button"
                className={onlyWithEa ? 'btn btn-primary' : 'btn'}
                style={{ padding: '4px 10px', fontSize: 12 }}
                aria-pressed={onlyWithEa}
                onClick={() => setOnlyWithEa((v) => !v)}
              >
                仅看有 MT5 EA
              </button>
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <input
              type="search"
              placeholder="搜索策略名 / 原理 / EA文件名..."
              aria-label="搜索策略"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{ width: 240 }}
            />
            <button
              type="button"
              className="btn"
              aria-expanded={allExpanded}
              onClick={handleToggleAll}
            >
              {allExpanded ? '全部收起' : '展开全部参数与细节'}
            </button>
          </div>
        </div>

        <div className="guide-cards-grid">
          {filteredStrategies.map((s) => {
            const guide = STRATEGY_GUIDES[s.id];
            const defaultParams: Record<string, number | boolean | string> = {};
            s.params.forEach((p) => {
              defaultParams[p.name] = p.default;
            });
            const tf = (['1m', '5m', '15m', '1h', '1d'].includes(s.default_timeframe)
              ? s.default_timeframe
              : '1h') as WorkbenchPreset['timeframe'];
            const liveTf = (['1m', '5m', '15m', '30m', '1h'].includes(s.default_timeframe)
              ? s.default_timeframe
              : '1h') as LiveChartPreset['timeframe'];

            return (
              <article key={s.id} className="guide-card">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                  <div>
                    <h3 style={{ margin: 0, fontSize: 15 }}>{s.name}</h3>
                    <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 2 }}>{s.id}</div>
                  </div>
                  <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                    <span className="badge">{s.category}</span>
                    <span className="badge">{s.default_timeframe}</span>
                    {guide?.eaFile && (
                      <span
                        className="badge"
                        style={{ color: 'var(--pos)', borderColor: 'var(--pos)' }}
                        title={guide.eaFile}
                      >
                        含 MT5 EA
                      </span>
                    )}
                  </div>
                </div>

                <p style={{ margin: '8px 0 0', fontSize: 13 }}>{guide?.principle ?? s.description}</p>

                {guide?.benchmark && (
                  <div
                    style={{
                      marginTop: 8,
                      padding: '6px 8px',
                      borderRadius: 6,
                      background: 'var(--surface-alt)',
                      fontSize: 12,
                      fontWeight: 600,
                    }}
                  >
                    实测基准：{guide.benchmark}
                  </div>
                )}

                <details className="guide-disclosure" onToggle={syncToggleAllState}>
                  <summary>查看适用行情、注意事项与默认参数 ({s.params.length})</summary>
                  <div className="guide-disclosure-body">
                    {guide && (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 10, fontSize: 12 }}>
                        <div>
                          <strong>适用行情：</strong>
                          {guide.bestFor}
                        </div>
                        <div style={{ color: 'var(--muted)' }}>
                          <strong>风险提示：</strong>
                          {guide.caution}
                        </div>
                        {guide.eaFile && (
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                            <span>
                              <strong>对应 EA 文件：</strong>
                              <code>ea/mt5/{guide.eaFile}</code>
                            </span>
                            <a
                              href={eaDownloadUrl(guide.eaFile)}
                              download={guide.eaFile}
                              className="btn"
                              style={{ padding: '2px 8px', fontSize: 11, textDecoration: 'none' }}
                            >
                              下载 .mq5
                            </a>
                          </div>
                        )}
                      </div>
                    )}

                    {s.params.length > 0 && (
                      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(175px, 1fr))', gap: 6 }}>
                        {s.params.map((p) => (
                          <div key={p.name} className="guide-param-chip">
                            <span style={{ color: 'var(--muted)', fontSize: 11 }}>{p.label}</span>
                            <span style={{ fontWeight: 600, fontSize: 12 }}>
                              {String(p.default)}
                              <span style={{ color: 'var(--muted)', fontWeight: 400, marginLeft: 4 }}>
                                ({p.name})
                              </span>
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </details>

                <div style={{ display: 'flex', gap: 8, marginTop: 'auto', paddingTop: 8, flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    className="btn"
                    style={{ flex: 1 }}
                    onClick={() => onApplyToWorkbench(buildWorkbenchPreset(s.id, tf, defaultParams))}
                  >
                    载入工作台回测
                  </button>
                  <button
                    type="button"
                    className="btn btn-primary"
                    style={{ flex: 1 }}
                    onClick={() =>
                      onApplyToLive({
                        strategy_id: s.id,
                        timeframe: liveTf,
                        params: defaultParams,
                      })
                    }
                  >
                    打开实时看盘
                  </button>
                  {guide?.eaFile && (
                    <a
                      href={eaDownloadUrl(guide.eaFile)}
                      download={guide.eaFile}
                      className="btn"
                      style={{ textDecoration: 'none', color: 'var(--pos)', borderColor: 'var(--pos)' }}
                      title={`下载 MT5 EA: ${guide.eaFile}`}
                    >
                      下载 EA
                    </a>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      </section>
    </div>
  );
}
