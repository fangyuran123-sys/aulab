import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { api } from '../api/client';
import type {
  DataSourceMapping,
  InstrumentSpec,
  LeaderboardEntry,
  LiveChartPreset,
  StrategySummary,
} from '../api/types';
import {
  LIVE_TEAM_A_IDS,
  LIVE_TEAM_B_S4_IDS,
  resolveStrategyDeepSpec,
  STRATEGY_DEEP_SPECS,
} from '../data/strategyDeepSpecs';
import type { WorkbenchPreset } from './SweepView';

interface StrategiesGuideViewProps {
  instruments: InstrumentSpec[];
  datasources: DataSourceMapping[];
  strategies: StrategySummary[];
  initialStrategyId?: string | null;
  onClearInitialStrategy?: () => void;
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

interface ArenaStrategyBadge {
  rank: number;
  tier: 'S' | 'A' | 'B' | 'C';
  score: number;
  sharpe: number;
  retPct: number;
  mddPct: number;
  winRatePct: number;
  profitFactor: number;
  payoffRatio: number;
  totalTrades: number;
  avgHoldHours: number;
}

const TEAM_A_SET = new Set<string>(LIVE_TEAM_A_IDS);
const TEAM_B_SET = new Set<string>(LIVE_TEAM_B_S4_IDS);
const LIVE_6_SET = new Set<string>([...LIVE_TEAM_A_IDS, ...LIVE_TEAM_B_S4_IDS]);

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
  builtin_dorsey_rvi_donchian: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 零参数寻优 · Donald Dorsey 相对波动率指数 RVI(10,14) 门控 20 根 Donchian 突破：用上涨/下跌 K 线的 10 根标准差经 14 根 Wilder 平滑判断波动率扩张方向（RVI > 60 确认向上扩张做多，RVI < 40 确认向下扩张做空），零均线、零成交量依赖，配 0.25%/ATR 定仓与 5.0 ATR 吊灯止盈。',
    bestFor: '1h 黄金高质量趋势突破核心引擎（6.5Y 夏普 1.008、收益回撤比 8.24x、最大回撤仅 13.87%，双倍摩擦下双源依然大幅盈利）。',
    caution: '与同属右侧趋势框架的 Range Filter 有一定波段重叠（6.5Y 相关 0.75），组合配置时建议与低相关鼓包/状态派搭配。',
    eaFile: 'AuLab_DorseyRvi_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 零寻优 · 6.5Y 1h +114.3% (dd 13.9%, 夏普 1.01, RM 8.24x, PF 1.43, 6/7年正) · OOS +1.49% (PF 1.31)',
  },
  builtin_atr_ratio_bulge: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 超低相关狙击型波动鼓包：监测短长周期波动率比 ATR(9)/ATR(36) 冲破 1.35 后首次回落至 1.20 以下的波动收敛节点，结合收盘价相对 SMA(20) 位置与 EMA(9) 斜率确认主方向入场，配 0.25%/ATR 定仓与 5.0 ATR 吊灯追踪。',
    bestFor: '1h 黄金 S 级组合正交增益王（与 Top 5 S 级全线相关 < 0.50，6.5Y 最大回撤仅 9.76%，历史与实盘双源显著拉高 Top 5 组合夏普 +0.043 / +0.266）。',
    caution: '属于低频狙击策略（年均约 26 笔），在单边无波动鼓包的慢牛阶段会较长时间空仓等待。',
    eaFile: 'AuLab_AtrRatioBulge_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 零寻优 · 6.5Y 1h +47.5% (dd 9.8%, 夏普 0.93, RM 4.87x, PF 1.68, 6/7年正) · OOS +1.98% (PF 7.80)',
  },
  builtin_swingarm_fib_pullback: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · TradingView 经典 BlackFlag SwingArm ATR(28)×5 宽幅单向棘轮确立主趋势并追踪波段极值，摒弃追高突破，等待价格回踩触碰 SwingArm 与极值间 61.8% 斐波那契回撤带并顺势收阳/阴企稳后右侧入场，配 0.25%/ATR 定仓与 5.0 ATR 吊灯止盈。',
    bestFor: '1h 黄金低相关波段回踩主力（与 Top 5 S 级相关全在 0.46–0.68，6/7 年正收益，宽吊灯 5.0~6.0 档双源稳健攀升）。',
    caution: '窄吊灯（≤4.5 ATR）在近期震荡行情中容易被提前洗出，建议保持默认的 5.0 ATR 以上追踪宽度。',
    eaFile: 'AuLab_SwingArmFib_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 零寻优 · 6.5Y 1h +89.9% (dd 19.6%, 夏普 0.87, RM 4.59x, PF 1.33, 6/7年正) · OOS +1.01% (PF 1.15)',
  },
  builtin_robust_mad_channel: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 非参数统计学抗极值通道：用滚动 30 根收盘价中位数 Median(30) 与一致性稳健标准差 1.4826×MAD 取代传统布林带均值/标准差，天然免疫黄金闪崩与新闻插针扭曲；结合 5 根中位数斜率确认趋势突破，配 0.25%/ATR 定仓与 5.0 ATR 吊灯止盈。',
    bestFor: '1h 黄金多新闻插针环境下的稳健通道突破（6/6 全档吊灯双源 100% 盈利，高摩擦 OTC 仍保持 +2.34% / PF 1.53）。',
    caution: '交易频率略高于慢周期策略（6.5 年 548 笔），实盘请确保点差控制在正常水平。',
    eaFile: 'AuLab_RobustMad_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 零寻优 · 6.5Y 1h +74.0% (dd 17.7%, 夏普 0.73, RM 4.18x, PF 1.23, 6/7年正) · OOS +2.71% (PF 1.64)',
  },
  builtin_chop_donchian: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 以分形维数指标 Choppiness Index(14) < 38.2 严格识别单边趋势展开态，屏蔽无序横盘噪音，仅在趋势态触发前 20 根 Donchian 通道突破，配 0.25%/ATR 定仓与 5.0 ATR 吊灯追踪。',
    bestFor: '1h 黄金低回撤趋势突破（6.5Y 最大回撤压至 14.18%，收益回撤比 4.31x，双倍摩擦下双源仍盈利）。',
    caution: '在 CHOP 长期高于 38.2 的宽幅震荡期内会自动静默观望，可能错过震荡区间内短波段。',
    eaFile: 'AuLab_ChopDonchian_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 零寻优 · 6.5Y 1h +61.1% (dd 14.2%, 夏普 0.69, RM 4.31x, PF 1.30, 5/7年正) · OOS +0.82% (PF 1.21)',
  },
  builtin_dorsey_mass_index: {
    principle:
      '🧩 低相关互补 (LOW_CORR) · Donald Dorsey 质量指数波动鼓包：计算 25 根 EMA(9)(H-L)/EMA(9)(EMA(9)(H-L)) 之合，当质量指数突破 27.0 形成反转鼓包后首次回落至 26.5 以下，顺应 SMA(20) 与 EMA(9) 方向狙击入场，配 0.25%/ATR 定仓与 5.0 ATR 吊灯。',
    bestFor: '1h 黄金极致正交防守拼图（与 Top 5 S 级最高相关性仅 0.399，6.5Y 最大回撤仅 9.40%，6/6 全档吊灯双源盈利且双源拉高 S 级组合夏普）。',
    caution: '属于超低频事件驱动策略（6.5 年 121 笔），更适合作为多策略组合的降回撤防守腿而非单独重仓。',
    eaFile: 'AuLab_DorseyMassIndex_XAU_1h.mq5',
    benchmark: '🧩 LOW_CORR · 零寻优 · 6.5Y 1h +27.4% (dd 9.4%, 夏普 0.65, RM 2.92x, PF 1.43, 最高相关 0.399) · OOS +2.09% (PF 2.51)',
  },
  builtin_wavetrend_pullback: {
    principle:
      '🧩 低相关互补 (LOW_CORR) · TradingView 全站第 1 高赞 LazyBear WaveTrend(10,21) 顺势回踩改造：用 EMA(200) 锚定宏观多空方向，放弃逆势抄底，等待 WaveTrend 回调至零轴下方（WT1 < 0）后金叉 WT2(4) 右侧重启入场（空头镜像），配 0.25%/ATR 定仓与 5.0 ATR 吊灯。',
    bestFor: '1h 黄金中长波段顺势回调接力（6/6 全档吊灯双源 100% 盈利，高摩擦 6.5Y +50.6% PF 1.25 / OTC +1.78% PF 1.56）。',
    caution: '在宏观趋势末端反转初期可能出现 1~2 次逆向回调止损，依赖宽吊灯控制盈亏比。',
    eaFile: 'AuLab_WaveTrend_XAU_1h.mq5',
    benchmark: '🧩 LOW_CORR · 零寻优 · 6.5Y 1h +81.4% (dd 22.9%, 夏普 0.83, RM 3.56x, PF 1.39, 6/7年正) · OOS +2.07% (PF 1.70)',
  },
  builtin_madrid_ribbon_pullback: {
    principle:
      '🧩 低相关互补 (LOW_CORR) · TradingView 经典 Madrid 多重均线丝带回踩：要求 EMA(10/20/30/50/100) 五线严格扇形排列且 EMA(100) 斜率同向，彻底过滤均线纠缠期；待价格回踩触碰 EMA(30) 并收同向实体站回 EMA(20) 后右侧入场，配 0.25%/ATR 定仓与 5.0 ATR 吊灯。',
    bestFor: '1h 黄金低换手强趋势接力（6.5 年仅 301 笔，PF 1.43，6/7 年正收益，双倍摩擦下双源均稳健盈利）。',
    caution: 'V 型急反转行情中五线完成扇形排列较慢，会放弃底部第一段利润。',
    eaFile: 'AuLab_MadridRibbon_XAU_1h.mq5',
    benchmark: '🧩 LOW_CORR · 零寻优 · 6.5Y 1h +76.0% (dd 26.9%, 夏普 0.82, RM 2.83x, PF 1.43, 301笔) · OOS +1.31% (PF 1.58)',
  },
  builtin_demark_rei_retest: {
    principle:
      '🧩 低相关互补 (LOW_CORR) · Tom DeMark 8 根范围扩张指数 REI(8) 回调重启：纯 OHLC 零均线结构，结合 100 根价格自洽方向，等待 REI 跌破 -45 超卖区后重新上穿 -45 且收阳线重启入场（空头镜像 +45 下穿），配 0.25%/ATR 定仓与 5.0 ATR 吊灯。',
    bestFor: '1h 黄金纯价格周期节奏重启（6 档吊灯 6.5Y 夏普全部落在 0.77–0.86 极平高原，高摩擦 OTC +1.81% PF 1.58）。',
    caution: '连续单边逼空不出现短期超卖回撤时会空仓等待，适合与突破派互补。',
    eaFile: 'AuLab_DeMarkRei_XAU_1h.mq5',
    benchmark: '🧩 LOW_CORR · 零寻优 · 6.5Y 1h +80.4% (dd 23.9%, 夏普 0.79, RM 3.36x, PF 1.36, 6/7年正) · OOS +2.15% (PF 1.73)',
  },
  builtin_cci100_regime_hook: {
    principle:
      '🧩 低相关互补 (LOW_CORR) · Donald Lambert CCI(20) ±100 极值锁定状态机：CCI 突破 +100 锁定多头态势（跌破 -100 切空头），在态势内等 CCI 回落至 [0, +50] 蓄力区重新勾头向上并收阳入场（空头镜像），零均线依赖，配 0.25%/ATR 定仓与 5.0 ATR 吊灯。',
    bestFor: '1h 黄金超低相关组合分散器（与现役 Top 5 S 级相关性全在 0.28–0.47，6/6 全档吊灯双源盈利，官方组合 ΔSharpe +0.020）。',
    caution: '交易笔数偏多（6.5 年 816 笔），对高滑点较敏感，实盘务必搭配低点差账户。',
    eaFile: 'AuLab_Cci100Hook_XAU_1h.mq5',
    benchmark: '🧩 LOW_CORR · 零寻优 · 6.5Y 1h +75.3% (dd 21.6%, 夏普 0.74, RM 3.49x, 相关 0.28~0.47) · OOS +2.14% (PF 1.42)',
  },
  builtin_variance_ratio_donchian: {
    principle:
      '🧩 低相关互补 (LOW_CORR) · 计量经济学 Lo-MacKinlay 方差比检验策略：在滚动 20 根 1h 对数收益率窗口计算 4 根方差与 4 倍单根方差之比 VR，仅当 VR > 1.10（统计显著正自相关趋势态）时放行前 20 根 Donchian 突破，配 0.25%/ATR 定仓与 5.0 ATR 吊灯。',
    bestFor: '1h 黄金低回撤统计学突破（6.5Y 最大回撤仅 12.56%，6/7 年正收益，6/6 全档吊灯双源全正，高摩擦 OTC +2.81% PF 2.56）。',
    caution: '在严格震荡或均值回归市（VR ≤ 1.10）会自动停手观望，交易频率偏低（232 笔）。',
    eaFile: 'AuLab_VarianceRatio_XAU_1h.mq5',
    benchmark: '🧩 LOW_CORR · 零寻优 · 6.5Y 1h +36.7% (dd 12.6%, 夏普 0.60, RM 2.92x, PF 1.35, 6/7年正) · OOS +3.03% (PF 2.77)',
  },
  builtin_runs_test_donchian: {
    principle:
      '🧩 低相关互补 (LOW_CORR) · 非参数统计学 Wald-Wolfowitz 游程检验策略：统计最近 25 根非零涨跌符号的游程聚类 Z 值，仅当 Z ≤ -1.0（连续同向成簇、拒绝高频正负交替）时放行前 20 根 Donchian 突破，配 0.25%/ATR 定仓与 5.0 ATR 吊灯。',
    bestFor: '1h 黄金超低回撤统计门控突破（6.5Y 最大回撤仅 11.26%，与 S 级相关仅 0.44–0.54，6/6 全档吊灯双源全正，高摩擦 OTC +3.10% PF 2.80）。',
    caution: '对单根急拉式突发突破反应较克制，需要连续数根同向符号聚簇后才会放行。',
    eaFile: 'AuLab_RunsTest_XAU_1h.mq5',
    benchmark: '🧩 LOW_CORR · 零寻优 · 6.5Y 1h +34.5% (dd 11.3%, 夏普 0.59, RM 3.06x, PF 1.37, 6/7年正) · OOS +3.28% (PF 2.99)',
  },
  builtin_chande_qstick_trend: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · Tushar Chande (1994) 零 Donchian 实体动能策略：计算 10 周期平均开收盘实体除以 Wilder ATR(14)，当 |Qstick/ATR| > 0.25、收盘破前一根极值且与 SMA(48) 同向时入场，配每交易日限 1 笔、IAR 逆波动分位定仓与 5L/5S 对称收盘吊灯。',
    bestFor: '1h 黄金全周期夏普 #1 主力引擎（6.5Y 夏普 1.425、RM 18.28x、全 5 宏观周期在高摩擦 2bp+3bp 下全正，组合 ΔSharpe +0.204）。',
    caution: '6.5 年 555 笔属中频顺势策略；COMEX 100oz 期货反手频率偏高，期货端建议搭配平静波动版或空仓入场约束。',
    eaFile: 'AuLab_ChandeQstick_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 百赛道#1 · 6.5Y 1h +263.5% (dd 14.4%, 夏普 1.43, RM 18.28x, PF 1.69, 5/5压力全正) · OOS +2.89% (PF 1.33, 21笔)',
  },
  builtin_monthly_open_week_ib: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 机构月度日历初始平衡突破：按 XAU Trading Day 严格聚合每个完整交易月前 5 个交易日高低点构筑月度 IB 区间，仅在小时收盘首次向上/向下穿越 IB 边界时触发入场，配 IAR 逆波动定仓与 5L/5S 对称收盘吊灯。',
    bestFor: '1h 黄金跨交易所核心配置腿（7/7 正年份、MDD 仅 9.75%、PF 2.10、高摩擦夏普 1.112，且在 XAU/OTC/COMEX GC/SHFE AU 全 4 交易所原生盈利）。',
    caution: '每月前 5 个完整交易日为区间构筑静默期，不产生开仓信号。',
    eaFile: 'AuLab_MonthlyOpenWeekIB_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 4所全正 · 6.5Y 1h +90.6% (dd 9.8%, 夏普 1.25, RM 9.29x, PF 2.10, 7/7年正) · OOS +2.91% (PF 54.47)',
  },
  builtin_soldiers_elder_power: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 三兵价格行为语法 + Alexander Elder 多空净能量共振：要求连续 3 根 ≥0.35 ATR 同向递进实体突破前 20 根极值，且 10 周期平滑 Elder 净能量 (H+L-2×EMA13)/ATR 超过 ±0.25，配 IAR 定仓与 5L/3S 非对称收盘吊灯。',
    bestFor: '1h 黄金全天候趋势主干（6.5Y 夏普 1.334、MDD 仅 9.95%、RM 14.93x、7/7 正年份，2022 加息熊市斩获 +13.8%，COMEX GC 斩获 +36.3%）。',
    caution: '要求连续三根大实体，对单根脉冲急涨行情入场相对克制。',
    eaFile: 'AuLab_SoldiersElderPower_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 7/7正年 · 6.5Y 1h +148.5% (dd 10.0%, 夏普 1.33, RM 14.93x, PF 1.90, 2022 +13.8%) · OOS +1.98% (PF 2.14)',
  },
  builtin_clv_tr_drift: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 零 Donchian 黄金拍卖微结构双因子：要求 10 周期收盘位置均值 |CLV| > 0.40 且 10 周期净实体占累计真实波幅比例 |Σ(C-O)/ΣTR| >= 0.40，叠加前 Bar 破位、每日限 1 笔、IAR 定仓与 5L/5S 对称吊灯。',
    bestFor: '1h 黄金超高盈亏比抗摩擦利器（6.5Y 98 笔极低换手、PF 2.75 居全库第一、高摩擦 PF 仍达 2.58、夏普 1.119，高摩擦组合阶梯首位入选）。',
    caution: '信号高度精选（年均约 15 笔），2022 年小幅回撤 -3.5%，建议与 2022 危机 Alpha 策略组合配置。',
    eaFile: 'AuLab_ClvTrDrift_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · #1 PF 2.75 · 6.5Y 1h +97.0% (dd 16.4%, 夏普 1.18, PF 2.75, 98笔) · OOS +5.59% (PF 4.87)',
  },
  builtin_tr_drift_parabolic_sar: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 零 Chandelier 出场正交策略：以 10 周期真实波幅漂移效率 > 0.45 过滤 20 周期破位，完全用 Wilder Parabolic SAR (0.02/0.20) 随极值加速收紧止损离场，彻底切断与常规吊灯策略的尾部共跌。',
    bestFor: '多策略组合的终极降回撤拼图（全 52 内置最高相关性仅 0.363、历史最大回撤仅 7.38%、2022 熊市 +4.5%、4/4 全交易所原生盈利）。',
    caution: 'SAR 加速收紧会在长波段中提前兑现利润，单策略绝对收益低于宽吊灯策略，核心价值在于把组合回撤砍半。',
    eaFile: 'AuLab_TrDriftParabolicSar_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · r≤0.36 · 6.5Y 1h +25.6% (dd 7.4%, 夏普 0.83, PF 1.61, 4所全正) · OOS +1.87% (PF 2.44)',
  },
  builtin_vr4_tr_drift: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 计量持续性方差比 × 真实波幅漂移：在 48 根小时对数收益计算无偏 Lo-MacKinlay 方差比 VR(4) > 1.10 锁定趋势正自相关区间，结合 10 周期净实体 TR 效率 >= 0.40 与 20 周期破位、IAR 定仓及 5L/3S 非对称吊灯。',
    bestFor: '1h 黄金全天候低回撤跨所引擎（7/7 正年份、MDD 仅 8.84%、PF 2.28、4/4 全交易所正收益，COMEX GC 斩获 +33.1%）。',
    caution: '震荡市 VR(4) <= 1.10 期间自动空仓回避，124 笔偏低频。',
    eaFile: 'AuLab_Vr4TrDrift_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 7/7正年 · 6.5Y 1h +53.1% (dd 8.8%, 夏普 0.99, RM 6.01x, PF 2.28, 4所全正) · OOS +0.23% (PF 1.19)',
  },
  builtin_calm_atr_qstick: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 零 Donchian 平静波动发射台 × Chande Qstick(10)：仅在相对波动率 ATR(14)/Close 处于前 100 根有效读数 ≤ 35% 平静分位时放行 Qstick(10)/ATR > 0.25 信号，配 SMA(48)、IAR 定仓与 5L/5S 对称吊灯。',
    bestFor: '2022 熊市危机 Alpha 与跨交易所全天候部署（高摩擦全 5 周期全正、2022 压力 +12.08%、2023 +33.04%，4/4 全交易所 GC +19.1% / AU +7.4%）。',
    caution: '极端高波动爆发中段会被 ≤35% 平静门槛拦截，专注捕捉波动起爆前夕的首段趋势。',
    eaFile: 'AuLab_CalmAtrQstick_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 4所全正 · 6.5Y 1h +189.8% (dd 24.3%, 夏普 1.12, RM 7.80x, 2022 +14.5%) · OOS +1.14% (PF 1.12, 14笔)',
  },
  builtin_supertrend_iar_trend: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 零 Donchian + 零 Chandelier 原生波动带策略：以 HL2 中价锚定的 Supertrend(10, 3.0) 状态翻转叠加 SMA(48) 顺势入场，由 Supertrend 反向翻转与初始 ATR 保护止损双重护航，配 IAR 逆波动定仓。',
    bestFor: '1h 黄金全天候无吊灯趋势主干（7/7 正年份、全 5 周期全正、2023 年斩获 +42.5%、OTC 13 笔 +5.93% PF 1.95、最大相关 0.40）。',
    caution: '418 笔换手适中，在剧烈来回扫盘的短期期货窗口波动偏大。',
    eaFile: 'AuLab_SupertrendIar_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 双零架构 · 6.5Y 1h +97.7% (dd 14.6%, 夏普 1.08, RM 6.67x, 7/7年正) · OOS +5.93% (PF 1.95, 13笔)',
  },
  builtin_bop_vr4_commitment: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 零 Donchian Igor Livshin 力量平衡 × 方差比持续性：要求 10 周期纯 OHLC 力量平衡 |BOP| > 0.30、48 小时方差比 VR(4) > 1.10 且收盘突破前 Bar 与 10 期前收盘，配 IAR 定仓与 5L/5S 对称吊灯。',
    bestFor: '1h 黄金高盈亏比全周期组合增强腿（6.5Y 夏普 1.192、PF 2.20、高摩擦夏普 1.026、全 5 周期全正含 2022 +10.84%，W86 组合阶梯首位入选）。',
    caution: '属精选低频动量（166 笔），要求实体主导度与序列正相关同时满足。',
    eaFile: 'AuLab_BopVr4Commitment_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 5/5全正 · 6.5Y 1h +114.4% (dd 14.3%, 夏普 1.19, RM 7.98x, PF 2.20, 2022 +10.8%) · OOS +0.50% (PF 1.16)',
  },
  builtin_ehlers_rvi_vigor: {
    principle:
      '🚀 双通道全过 (DUAL_PASS) · 零 Donchian John Ehlers 相对活力指数 (RVI-10)：以 4 阶对称 FIR 滤波平滑 10 周期 (C-O)/(H-L) 活力比值，要求 |RVI| > 0.25 且领先 4 阶 FIR 信号线，结合前 Bar 破位、SMA(48)、IAR 定仓与 5L/5S 对称吊灯。',
    bestFor: '1h 黄金全周期抗摩擦与跨交易所部署（全 5 周期高摩擦 2bp+3bp 全部正收益，XAU/OTC/COMEX GC/SHFE AU 全 4 交易所原生盈利，AU +11.3% 夏普 2.98）。',
    caution: '相对单笔最大回撤 22.4%，建议搭配低回撤 SAR/IB 策略等风险或风险平价 (WF-ERC) 组合运行。',
    eaFile: 'AuLab_EhlersRviVigor_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 4所全正 · 6.5Y 1h +139.4% (dd 22.4%, 夏普 1.04, RM 6.22x, PF 1.61, 5/5压力全正) · OOS +4.01% (PF 1.59, 15笔)',
  },
  builtin_first2h_ib_clv_st: {
    principle:
      '🏆 Wave-3 零吊灯 1h 总冠军 (W133/W168 DUAL_PASS)：按品种交易日时钟记录首 2 小时开盘区间 (First-2h IB)，突破叠加 CLV(6) 同向确认，采用平滑线性 [0.5, 1.0] CLV 信念仓位与宽 SuperTrend(14, 4.5) 翻转止损。',
    bestFor: '1h 黄金全周期核心主力（加压夏普 1.438、MDD 仅 9.15%、7/7 年全正、OTC 加压 2.124、30bp 极端摩擦存活），全线抬升 WF-ERC 组合并降回撤。',
    caution: 'conviction_floor=0.50 为默认平滑线性分级；设为 1.0 可切换回未分级原版 W133。切勿强加保本/时间止损。',
    eaFile: 'AuLab_First2hIbClvSt_XAU_1h.mq5',
    benchmark: '🏆 DUAL_PASS · 零吊灯 1h 历史新高 · Duka 加压夏普 1.438 (MDD 9.15%, 7/7年全正) · OTC 加压 2.124 · 30bp RT 存活',
  },
  builtin_contango_tr_drift_chand: {
    principle:
      '🏆 Wave-3 波动率期限结构主力 (W108 DUAL_PASS)：仅在波动率升水压缩态 ATR(5)/ATR(20) < 0.85 时触发，叠加前 Bar 破位、SMA(48) 与 10 周期 TR 实体漂移效率 >= 0.35，对称 5.0 ATR 收盘吊灯止损。',
    bestFor: '全天候抗摩擦部署（7/7 年全正、5/5 加压区间全正、COMEX GC 3x 成本 +40.6%、SHFE AU 3x 成本 +1.0%）。',
    caution: '属精选低频趋势（6.5 年约 89 笔），单月可能空仓等待升水压缩窗口。',
    eaFile: 'AuLab_ContangoTrDriftChand_XAU_1h.mq5',
    benchmark: '🏆 DUAL_PASS · 7/7年全正 · 4所3x全赚 · Duka 加压 1.172 (+113.2%, MDD 14.5%) · GC 3x +40.6%',
  },
  builtin_contango_tr_drift_st: {
    principle:
      '🚀 Wave-3 零吊灯波动率升水主力 (W113 DUAL_PASS)：与 W108 共享升水压缩 + TR Drift(10) 入场机制，出场替换为零 Chandelier 的 SuperTrend(10, 3.0) 翻转止损。',
    bestFor: '高爆发实盘 OTC 与期货跨市场移植（实盘 OTC 加压夏普 3.35 PF 6.87，COMEX GC 3x +48.6%，SHFE AU 3x +1.33%）。',
    caution: '单腿胜率约 44%~47%，靠高盈亏比取胜，适合与多周期策略共同做 WF-ERC 风险平价。',
    eaFile: 'AuLab_ContangoTrDriftSt_XAU_1h.mq5',
    benchmark: '🚀 DUAL_PASS · 零吊灯 · OTC 加压夏普 3.35 (+11.4%, PF 6.87) · GC 3x +48.6% · AU 3x +1.33%',
  },
  builtin_calm_l1_median_st: {
    principle:
      '⭐ Wave-3 非参数顺序统计量正交主力 (W159 DUAL_PASS)：以抗极值 L1 滚动中位数 Median(12)/Median(48) 交叉叠加 CLV(6) 确认，受冷静波动门控（ATR<=前60中位）保护，宽 SuperTrend(14, 4.5) 离场。',
    bestFor: '极低相关性组合分散（全 62 内置 max |r| 仅 0.353，与 W133 仅 +0.107，COMEX GC +49.9% 夏普 2.81），同步抬升 P1/P2 与 Apex-Med（1.583）。',
    caution: '2022 震荡年微亏 -3.6%，但 2023 (+28.1%) 与 2024–26 (+36.7%) 强补齐组合短板。',
    eaFile: 'AuLab_CalmL1MedianSt_XAU_1h.mq5',
    benchmark: '⭐ DUAL_PASS · 零吊灯 · max |r| 0.353 · GC +49.9% (夏普 2.81) · 抬升因果 P1(+0.043)/P2(+0.015)',
  },
  builtin_mtf_6h_calm_qstick_st: {
    principle:
      '🏆 Wave-3 零延迟 +0h 6H 跨周期主力 (W155 DUAL_PASS)：运行在 1h 图表内，按交易日时钟实时封柱 6H 宏观 K 线（100% +0h 同柱成交），冷静波动 × 6H Qstick(14) 入场，6H SuperTrend(14, 3.0) 离场。',
    bestFor: '跨周期降噪核心腿（7/7 年全正、5/5 区间全正、与 W133 相关仅 0.303），单腿把 H1-P2-Clean 抬升至 H1-P2-Plus (1.561)。',
    caution: '仅在 6H 交易日封柱时刻触发决策，盘中小波动不发信号。',
    eaFile: 'AuLab_Mtf6hCalmQstickSt_XAU_1h.mq5',
    benchmark: '🏆 DUAL_PASS · 零吊灯 · 100% +0h 6H · Duka 加压 1.141 (+147.2%, 7/7年全正) · 样本外 1.799',
  },
  builtin_mtf_6h_stoch_lock_st: {
    principle:
      '🏆 Wave-3 零延迟 +0h 6H 趋势锁主力 (W162 DUAL_PASS)：1h 引擎内封柱 6H K 线，捕捉 6H 随机指标 %K(14) 首次连续 3 根钝化锁死（>=80/<=20）+ CLV(6) 确认，6H SuperTrend(14, 3.0) 翻转离场。',
    bestFor: '强趋势延续与组合全面增益（历史与冻结 OTC 双样本 × Plain/Deadband 双规则全线抬升 H1-P2-Clean 并降回撤，GC +50.3%）。',
    caution: 'OTC 样本笔数较少（3 笔），建议作为 H1-Wave3-Apex 多周期组合的一员而非单独重仓。',
    eaFile: 'AuLab_Mtf6hStochLockSt_XAU_1h.mq5',
    benchmark: '🏆 DUAL_PASS · 零吊灯 · +0h 6H · Duka 加压 1.058 (5/5区间全正) · GC +50.3% · 双样本提夏普降回撤',
  },
  builtin_mtf_8h_ehlers_rvi_sar: {
    principle:
      '🏆 Wave-3 零延迟 +0h 8H 全市场主力 (W155 DUAL_PASS)：1h 引擎内封柱 8H K 线（100% +0h 同柱成交 r=1.000），8H 破位 + SMA(20) + Ehlers 对称加权 RVI(6) 入场，8H 慢速抛物线 Slow-SAR(2.5 ATR) 追踪离场。',
    bestFor: '四交易所全天候部署（7/7 年全正、2022 +18.3%、OTC 加压 2.82 PF 9.67、3x 成本 GC +50.2% 与 AU +3.6%）。',
    caution: '属中长波段 8H 策略，持仓数日至数周，需预留足够历史 H1 K 线用于 8H 封柱预热。',
    eaFile: 'AuLab_Mtf8hEhlersRviSar_XAU_1h.mq5',
    benchmark: '🏆 DUAL_PASS · 零吊灯 · +0h 8H r=1.000 · 7/7年全正 · OTC 2.82 (PF 9.67) · GC +53.6% · AU +4.12%',
  },
  builtin_mtf_8h_contango_qstick_st: {
    principle:
      '🏆 Wave-3 组合留一法 #1 功勋 (W155 +0h 8H 宏观支柱)：1h 内封柱 8H K 线（99.1% +0h），8H 波动率升水 ATR(5)/ATR(20)<0.85 × Qstick(6) 入场，8H SuperTrend(10, 2.5) 翻转止损。',
    bestFor: 'H1-P2-Plus / H1-Wave3-Apex 风险平价核心引擎（Duka 加压 1.280、MDD 10.9%、样本外 2.129，W144 LOO 贡献 +0.085 P2 / +0.140 P3，GC +26.5%、AU +6.15%）。',
    caution: '因 8H 低频精选（6.5 年 58 笔），主要定位为多周期组合核心支柱而非高频独立策略。',
    eaFile: 'AuLab_Mtf8hContangoQstickSt_XAU_1h.mq5',
    benchmark: '🏆 W144 LOO #1 (+0.085 P2) · 零吊灯 +0h 8H · Duka 加压 1.280 (MDD 10.9%, 样本外 2.129) · AU +6.15%',
  },
  builtin_mtf_12h_dual_clv_wicksar: {
    principle:
      '🏆 Wave-3 半日盘跨周期主力 (W167 DUAL_PASS)：按交易日时钟拆分为 2 根 12H 全球半日盘 K 线，10 期（5日）动量方向与 5 期 CLV 同向共振入场，12H 慢速影线抛物线 Wick-SAR(2.5 ATR, af 0.01/0.10) 离场。',
    bestFor: '低回撤跨周期平滑（MDD 仅 9.99%、7/7 年全正、2022 +11.45%、双数据源 12/12 止损宽度全正、GC +27.3%、AU +0.71%，双样本双规则抬升 H1-P2-Clean）。',
    caution: '每交易日仅封柱 2 次（亚欧早盘与美盘尾盘），适合耐心持有波段趋势。',
    eaFile: 'AuLab_Mtf12hDualClvWicksar_XAU_1h.mq5',
    benchmark: '🏆 DUAL_PASS · 零吊灯 +0h 12H · Duka 加压 0.933 (MDD 9.99%, 7/7年全正, 12/12宽度正) · GC +27.3%',
  },
  builtin_mtf_1d_wick_sar: {
    principle:
      '🏆 Wave-3 日线宏观稳压锚 (W102/W155 +0h 1d)：1h 内按交易日时钟封柱 1d 日线（98.4% +0h 成交），日线收盘穿越 SMA(20) × CLV(5) > 0.25 入场，日线影线抛物线 Wick-SAR(2.5 ATR) 离场。',
    bestFor: '组合终极回撤压舱石（全历史 MDD 仅 3.39%、7/7 年全正、max |r|=0.370，W144 留一法独占 -1.30pp 回撤压降）。',
    caution: '需 60 个交易日 ATR 预热（约 1400 根 1h K 线），适合中长期组合配置。',
    eaFile: 'AuLab_Mtf1dWickSar_XAU_1h.mq5',
    benchmark: '🏆 W144 LOO #2 (-1.30pp MDD) · 零吊灯 +0h 1d · Duka 加压 0.852 (MDD 3.39%, 7/7年全正)',
  },
  builtin_mtf_1d_dual_clv_wicksar: {
    principle:
      '🏆 Wave-3 四市场全胜日线主力 (W122/W155 +0h 1d)：1h 内封柱 1d 日线（97.6% +0h 成交），20 日动量方向与 5 日 CLV 同向共振入场，日线影线抛物线 Wick-SAR(2.5 ATR) 离场。',
    bestFor: '短预热（20 日）跨市场宏观趋势（四交易所 3x 成本全正：OTC +2.05% PF 2.28、COMEX GC +34.4%、SHFE AU +6.0%，W144 留一法 +0.048 / -0.30pp）。',
    caution: '日线低频持仓周期长，与 1h/6H/8H/12H 策略构成完整五层多周期梳状结构。',
    eaFile: 'AuLab_Mtf1dDualClvWicksar_XAU_1h.mq5',
    benchmark: '🏆 四市场 3x 全赚 · 零吊灯 +0h 1d · Duka 加压 0.807 (MDD 9.22%) · OTC PF 2.28 · GC 3x +34.4% · AU 3x +6.0%',
  },
};

type GroupFilter =
  | '全部'
  | 'A+B 实盘 6 腿'
  | 'S 级策略'
  | '趋势跟踪'
  | '波动率突破'
  | '时段动量'
  | '日内突破'
  | '均值回归';

type SortKey = 'rank' | 'sharpe' | 'return' | 'mdd';

const GROUP_FILTERS: GroupFilter[] = [
  '全部',
  'A+B 实盘 6 腿',
  'S 级策略',
  '趋势跟踪',
  '波动率突破',
  '时段动量',
  '日内突破',
  '均值回归',
];

function percentileScore(values: number[], target: number): number {
  if (values.length <= 1) return 100;
  let less = 0;
  let equal = 0;
  for (const v of values) {
    if (v < target) less += 1;
    else if (v === target) equal += 1;
  }
  return ((less + 0.5 * equal) / values.length) * 100;
}

function buildArenaBadgeMap(entries: LeaderboardEntry[]): Map<string, ArenaStrategyBadge> {
  if (!entries.length) return new Map();
  const sharpes = entries.map((e) => Number(e.metrics.sharpe_ratio ?? 0));
  const rets = entries.map((e) => Number(e.metrics.total_return_pct ?? 0));
  const retMdds = entries.map((e) => {
    const r = Number(e.metrics.total_return_pct ?? 0);
    const dd = Math.abs(Number(e.metrics.max_drawdown_pct ?? 0));
    return dd > 0.0001 ? r / dd : r > 0 ? r : 0;
  });
  const pfs = entries.map((e) => {
    const pf = Number(e.metrics.profit_factor ?? 0);
    return Number.isFinite(pf) ? pf : 0;
  });

  const bestBySid = new Map<string, { score: number; entry: LeaderboardEntry }>();
  entries.forEach((entry, idx) => {
    const comp =
      0.4 * percentileScore(sharpes, sharpes[idx]) +
      0.3 * percentileScore(retMdds, retMdds[idx]) +
      0.2 * percentileScore(rets, rets[idx]) +
      0.1 * percentileScore(pfs, pfs[idx]);
    const prev = bestBySid.get(entry.strategy_id);
    if (!prev || comp > prev.score) {
      bestBySid.set(entry.strategy_id, { score: comp, entry });
    }
  });

  const ordered = Array.from(bestBySid.values()).sort(
    (a, b) =>
      b.score - a.score ||
      Number(b.entry.metrics.sharpe_ratio ?? -99) - Number(a.entry.metrics.sharpe_ratio ?? -99),
  );

  const map = new Map<string, ArenaStrategyBadge>();
  ordered.forEach((item, idx) => {
    const m = item.entry.metrics;
    const sharpe = Number(m.sharpe_ratio ?? 0);
    const retPct = Number(m.total_return_pct ?? 0);
    const mddPct = Math.abs(Number(m.max_drawdown_pct ?? 0));
    const winRatePct = Number(m.win_rate_pct ?? 0);
    const pf = Number.isFinite(Number(m.profit_factor)) ? Number(m.profit_factor) : 0;
    const w = winRatePct / 100;
    const payoffRatio = w > 0.001 && pf > 0 ? (pf * (1 - w)) / w : 0;
    const tier: 'S' | 'A' | 'B' | 'C' =
      retPct <= 0 || sharpe <= 0
        ? 'C'
        : item.score >= 78 && sharpe >= 0.6
          ? 'S'
          : item.score >= 55 && sharpe >= 0.35
            ? 'A'
            : item.score >= 30
              ? 'B'
              : 'C';

    map.set(item.entry.strategy_id, {
      rank: idx + 1,
      tier,
      score: Math.round(item.score * 10) / 10,
      sharpe,
      retPct,
      mddPct,
      winRatePct,
      profitFactor: pf,
      payoffRatio,
      totalTrades: Number(m.total_trades ?? 0),
      avgHoldHours: Number(m.avg_bars_held ?? 0),
    });
  });
  return map;
}

function formatHoldDuration(hours: number): string {
  if (!Number.isFinite(hours) || hours <= 0) return '--';
  if (hours < 24) return `${hours.toFixed(1)}h`;
  return `${(hours / 24).toFixed(1)}天`;
}

function eaDownloadUrl(filename: string, mode: 'hedging' | 'netting' = 'hedging'): string {
  return `/api/ea/download/${encodeURIComponent(filename)}?mode=${mode}`;
}

export function StrategiesGuideView({
  instruments,
  datasources,
  strategies,
  initialStrategyId,
  onClearInitialStrategy,
  onApplyToWorkbench,
  onApplyToLive,
}: StrategiesGuideViewProps) {
  const [searchQuery, setSearchQuery] = useState('');
  const [groupFilter, setGroupFilter] = useState<GroupFilter>('全部');
  const [onlyWithEa, setOnlyWithEa] = useState(false);
  const [sortBy, setSortBy] = useState<SortKey>('rank');
  const [arenaEntries, setArenaEntries] = useState<LeaderboardEntry[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);

  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const modalTitleId = useId();

  useEffect(() => {
    let active = true;
    api
      .getLatestArena()
      .then((res) => {
        if (active && res?.entries) setArenaEntries(res.entries);
      })
      .catch(() => {
        // Arena benchmark enrichment is optional; view still renders full specs offline.
      });
    return () => {
      active = false;
    };
  }, []);

  const arenaMap = useMemo(() => buildArenaBadgeMap(arenaEntries), [arenaEntries]);

  // Open detail modal when navigated from MonitorHomeView or another page
  useEffect(() => {
    if (initialStrategyId && strategies.some((s) => s.id === initialStrategyId)) {
      setActiveId(initialStrategyId);
      onClearInitialStrategy?.();
    }
  }, [initialStrategyId, strategies, onClearInitialStrategy]);

  // Sync native <dialog> showModal() lifecycle with activeId
  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (activeId) {
      if (!dlg.open) {
        dlg.showModal();
      }
      dlg.scrollTop = 0;
    } else if (dlg.open) {
      dlg.close();
    }
  }, [activeId]);

  // Safari fallback for declarative closedby="any" (guarded strictly by feature detection)
  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    const handleClose = () => {
      dlg.returnValue = '';
      setActiveId(null);
    };
    dlg.addEventListener('close', handleClose);

    if ('closedBy' in HTMLDialogElement.prototype) {
      return () => {
        dlg.removeEventListener('close', handleClose);
      };
    }

    let pressedOutside = false;
    const isOutside = (e: PointerEvent) => {
      const r = dlg.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    const onPointerDown = (e: PointerEvent) => {
      pressedOutside = isOutside(e);
    };
    const onPointerUp = (e: PointerEvent) => {
      if (pressedOutside && isOutside(e)) dlg.close();
      pressedOutside = false;
    };
    dlg.addEventListener('pointerdown', onPointerDown);
    dlg.addEventListener('pointerup', onPointerUp);
    return () => {
      dlg.removeEventListener('close', handleClose);
      dlg.removeEventListener('pointerdown', onPointerDown);
      dlg.removeEventListener('pointerup', onPointerUp);
    };
  }, []);

  const filteredStrategies = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const list = strategies.filter((s) => {
      const guide = STRATEGY_GUIDES[s.id];
      const badge = arenaMap.get(s.id);
      const deep = resolveStrategyDeepSpec(s, guide);
      if (groupFilter === 'A+B 实盘 6 腿' && !LIVE_6_SET.has(s.id)) return false;
      if (groupFilter === 'S 级策略' && badge?.tier !== 'S') return false;
      if (
        groupFilter !== '全部' &&
        groupFilter !== 'A+B 实盘 6 腿' &&
        groupFilter !== 'S 级策略' &&
        s.category !== groupFilter
      ) {
        return false;
      }
      if (onlyWithEa && !guide?.eaFile) return false;
      if (!q) return true;
      const hay = [
        s.id,
        s.name,
        s.category,
        s.description,
        deep.metaphor,
        deep.family,
        deep.calc,
        deep.entry,
        deep.exit,
        guide?.principle ?? '',
        guide?.bestFor ?? '',
        guide?.eaFile ?? '',
      ]
        .join(' ')
        .toLowerCase();
      return hay.includes(q);
    });

    const liveOrder = new Map<string, number>([
      ...LIVE_TEAM_A_IDS.map((id, i) => [id, i] as const),
      ...LIVE_TEAM_B_S4_IDS.map((id, i) => [id, 10 + i] as const),
    ]);

    return [...list].sort((a, b) => {
      if (groupFilter === 'A+B 实盘 6 腿') {
        return (liveOrder.get(a.id) ?? 99) - (liveOrder.get(b.id) ?? 99);
      }
      const ba = arenaMap.get(a.id);
      const bb = arenaMap.get(b.id);
      if (sortBy === 'sharpe') return (bb?.sharpe ?? -99) - (ba?.sharpe ?? -99);
      if (sortBy === 'return') return (bb?.retPct ?? -999) - (ba?.retPct ?? -999);
      if (sortBy === 'mdd') return (ba?.mddPct ?? 999) - (bb?.mddPct ?? 999);
      return (ba?.rank ?? 999) - (bb?.rank ?? 999);
    });
  }, [strategies, arenaMap, groupFilter, onlyWithEa, searchQuery, sortBy]);

  const sTierCount = useMemo(
    () => strategies.filter((s) => arenaMap.get(s.id)?.tier === 'S').length,
    [strategies, arenaMap],
  );

  const buildWorkbenchPreset = useCallback(
    (
      strategyId: string,
      timeframe: WorkbenchPreset['timeframe'],
      params: Record<string, number | boolean | string>,
    ): WorkbenchPreset => {
      const xauSpec = instruments.find((i) => i.code === 'XAU');
      const xauDs =
        datasources.find((d) => d.instrument === 'XAU' && d.source_timeframe === '1h') ??
        datasources.find((d) => d.instrument === 'XAU') ??
        datasources[0];
      const now = new Date();
      const end = now.toISOString().slice(0, 10);
      const start = new Date(now.getTime() - 365 * 86400 * 1000).toISOString().slice(0, 10);
      return {
        strategy_id: strategyId,
        instrument: 'XAU',
        datasource_id: xauDs?.id ?? 'xau-dukascopy-bid-1h',
        contract_mode: 'single',
        contract: xauDs?.id === 'xau-dukascopy-bid-1h' ? 'XAUUSD' : 'XAUUSD.OTC',
        roll_adjust: 'backward_additive',
        timeframe,
        start_date: start,
        end_date: end,
        params,
        cost: {
          initial_capital: 10000,
          margin_mode: 'rate',
          margin_rate: xauSpec?.default_cost.margin_rate ?? 0.01,
          fixed_margin: 0,
          contract_size: 4,
          commission_mode: 'ratio',
          commission_value: 0.0002,
          slippage_mode: 'bps',
          slippage_value: 3.0,
        },
      };
    },
    [instruments, datasources],
  );

  const activeStrategy = useMemo(
    () => (activeId ? strategies.find((s) => s.id === activeId) ?? null : null),
    [activeId, strategies],
  );

  const activeIndex = useMemo(
    () => (activeId ? filteredStrategies.findIndex((s) => s.id === activeId) : -1),
    [activeId, filteredStrategies],
  );

  function stepModal(delta: -1 | 1) {
    if (filteredStrategies.length === 0) return;
    const base = activeIndex >= 0 ? activeIndex : 0;
    const nextIdx = (base + delta + filteredStrategies.length) % filteredStrategies.length;
    setActiveId(filteredStrategies[nextIdx].id);
  }

  function makeDefaultParams(s: StrategySummary): Record<string, number | boolean | string> {
    const out: Record<string, number | boolean | string> = {};
    s.params.forEach((p) => {
      out[p.name] = p.default;
    });
    return out;
  }

  const activeGuide = activeStrategy ? STRATEGY_GUIDES[activeStrategy.id] : undefined;
  const activeArena = activeStrategy ? arenaMap.get(activeStrategy.id) : undefined;
  const activeDeep = activeStrategy ? resolveStrategyDeepSpec(activeStrategy, activeGuide) : null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Compact Hero & Filter Header */}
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
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <h1 style={{ margin: 0, fontSize: 18 }}>策略图鉴 · 卡片式原理百科</h1>
              <span className="badge">共 {strategies.length} 套策略</span>
              {sTierCount > 0 && (
                <span className="badge" style={{ color: 'var(--gold)', borderColor: 'var(--gold)' }}>
                  S 级 {sTierCount} 套
                </span>
              )}
              <span className="badge" style={{ color: 'var(--pos)', borderColor: 'var(--pos)' }}>
                A+B 实盘 6 腿已标注
              </span>
            </div>
            <p style={{ margin: '4px 0 0', fontSize: 13, color: 'var(--muted)' }}>
              点击任意策略卡片即可打开完整拆解弹窗：看清「指标怎么算 → 何时开仓 → 何时平仓（移动止盈/止损）→ 仓位风控 → 赚钱逻辑与全部参数」。
            </p>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <input
              type="search"
              placeholder="搜策略名 / 指标 / 比喻 / EA..."
              aria-label="搜索策略"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{ width: 220 }}
            />
            <select
              aria-label="排序方式"
              value={sortBy}
              onChange={(e) => setSortBy(e.target.value as SortKey)}
              style={{ width: 'auto', minWidth: 132 }}
            >
              <option value="rank">按综合评级排序</option>
              <option value="sharpe">按夏普最高</option>
              <option value="return">按累计收益</option>
              <option value="mdd">按回撤最小</option>
            </select>
          </div>
        </div>

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }} role="group" aria-label="策略分组筛选">
            {GROUP_FILTERS.map((cat) => (
              <button
                key={cat}
                type="button"
                className={groupFilter === cat ? 'btn btn-primary' : 'btn'}
                style={{ padding: '4px 11px', fontSize: 12 }}
                aria-pressed={groupFilter === cat}
                onClick={() => setGroupFilter(cat)}
              >
                {cat}
              </button>
            ))}
          </div>
          <label
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
              fontSize: 12,
              cursor: 'pointer',
              flexDirection: 'row',
              color: 'var(--muted)',
            }}
          >
            <input
              type="checkbox"
              checked={onlyWithEa}
              onChange={(e) => setOnlyWithEa(e.target.checked)}
              style={{ width: 'auto' }}
            />
            <span>仅看含 MT5 EA</span>
          </label>
        </div>
      </section>

      {/* Clickable Strategy Atlas Card Grid */}
      <section className="strategy-atlas-grid" aria-label={`策略卡片列表，共 ${filteredStrategies.length} 套`}>
        {filteredStrategies.map((s) => {
          const guide = STRATEGY_GUIDES[s.id];
          const arena = arenaMap.get(s.id);
          const deep = resolveStrategyDeepSpec(s, guide);
          const defaultParams = makeDefaultParams(s);
          const tf = (['1m', '5m', '15m', '1h', '1d'].includes(s.default_timeframe)
            ? s.default_timeframe
            : '1h') as WorkbenchPreset['timeframe'];
          const liveTf = (['1m', '5m', '15m', '30m', '1h'].includes(s.default_timeframe)
            ? s.default_timeframe
            : '1h') as LiveChartPreset['timeframe'];
          const isTeamA = TEAM_A_SET.has(s.id);
          const isTeamB = TEAM_B_SET.has(s.id);

          return (
            <article key={s.id} className="strategy-atlas-card">
              <header className="strategy-atlas-head">
                <div className="strategy-atlas-badges">
                  {arena && (
                    <span className={`lb-tier lb-tier-${arena.tier}`}>
                      {arena.tier} 级 #{arena.rank}
                    </span>
                  )}
                  {isTeamA && (
                    <span className="strategy-live-pill is-team-a">
                      实盘 A 组 {deep.liveMagic ? `#${deep.liveMagic}` : ''}
                    </span>
                  )}
                  {isTeamB && (
                    <span className="strategy-live-pill is-team-b">
                      实盘 B 组 S4 {deep.liveMagic ? `#${deep.liveMagic}` : ''}
                    </span>
                  )}
                  <span className="badge">{deep.family}</span>
                  {!Object.hasOwn(STRATEGY_DEEP_SPECS, s.id) && (
                    <span className="badge">基础模板说明</span>
                  )}
                  <span className="badge">{s.default_timeframe}</span>
                  {guide?.eaFile && (
                    <span className="badge" style={{ color: 'var(--pos)', borderColor: 'var(--pos)' }}>
                      含 EA
                    </span>
                  )}
                </div>
                <h2 className="strategy-atlas-title">
                  <button
                    type="button"
                    className="strategy-card-trigger"
                    onClick={() => setActiveId(s.id)}
                  >
                    {s.name}
                  </button>
                </h2>
                <p className="strategy-atlas-metaphor">“{deep.metaphor}”</p>
              </header>

              <div className="strategy-atlas-body">
                {arena ? (
                  <div className="strategy-atlas-metrics">
                    <div>
                      <span>夏普</span>
                      <strong className={arena.sharpe >= 1 ? 'pos' : ''}>{arena.sharpe.toFixed(2)}</strong>
                    </div>
                    <div>
                      <span>6.5年收益</span>
                      <strong className={arena.retPct >= 0 ? 'pos' : 'neg'}>
                        {arena.retPct >= 0 ? '+' : ''}
                        {arena.retPct.toFixed(1)}%
                      </strong>
                    </div>
                    <div>
                      <span>最大回撤</span>
                      <strong className="neg">{arena.mddPct.toFixed(1)}%</strong>
                    </div>
                    <div>
                      <span>胜率 / 赔率</span>
                      <strong>
                        {arena.winRatePct.toFixed(0)}% · {arena.payoffRatio > 0 ? `${arena.payoffRatio.toFixed(1)}R` : '--'}
                      </strong>
                    </div>
                  </div>
                ) : (
                  <div className="strategy-atlas-rhythm">{deep.holdRhythm}</div>
                )}

                <p className="strategy-atlas-excerpt">{guide?.principle ?? s.description}</p>
              </div>

              <footer className="strategy-atlas-foot">
                <span className="strategy-atlas-more">点击卡片查看 4 步运行拆解 →</span>
                <div className="strategy-atlas-actions">
                  <button
                    type="button"
                    className="btn"
                    style={{ padding: '4px 9px', fontSize: 11.5 }}
                    onClick={() => onApplyToWorkbench(buildWorkbenchPreset(s.id, tf, defaultParams))}
                  >
                    回测
                  </button>
                  <button
                    type="button"
                    className="btn btn-primary"
                    style={{ padding: '4px 9px', fontSize: 11.5 }}
                    onClick={() =>
                      onApplyToLive({
                        strategy_id: s.id,
                        timeframe: liveTf,
                        params: defaultParams,
                      })
                    }
                  >
                    看盘
                  </button>
                  {guide?.eaFile && (
                    <a
                      href={eaDownloadUrl(guide.eaFile, 'hedging')}
                      download={guide.eaFile}
                      className="btn"
                      style={{ padding: '4px 9px', fontSize: 11.5, textDecoration: 'none' }}
                      title={`下载锁仓版 ${guide.eaFile}`}
                    >
                      EA
                    </a>
                  )}
                </div>
              </footer>
            </article>
          );
        })}
      </section>

      {filteredStrategies.length === 0 && (
        <section className="card" style={{ textAlign: 'center', padding: 32, color: 'var(--muted)' }}>
          当前筛选条件下没有匹配的策略，清空搜索词或切换分组再试试。
        </section>
      )}

      {/* Native <dialog> Strategy Deep-Dive Modal */}
      <dialog
        ref={dialogRef}
        className="strategy-detail-dialog"
        aria-labelledby={modalTitleId}
        {...({ closedby: 'any' } as Record<string, string>)}
      >
        {activeStrategy && activeDeep && (
          <div className="strategy-modal-shell">
            <header className="strategy-modal-header">
              <div style={{ minWidth: 0, flex: 1 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
                  {activeArena && (
                    <span className={`lb-tier lb-tier-${activeArena.tier}`}>
                      {activeArena.tier} 级 · 综合榜 #{activeArena.rank}
                    </span>
                  )}
                  {TEAM_A_SET.has(activeStrategy.id) && (
                    <span className="strategy-live-pill is-team-a">
                      实盘 A 组主力 {activeDeep.liveMagic ? `· 锁仓 Magic #${activeDeep.liveMagic}` : ''}
                    </span>
                  )}
                  {TEAM_B_SET.has(activeStrategy.id) && (
                    <span className="strategy-live-pill is-team-b">
                      实盘 B 组 S4 互补 {activeDeep.liveMagic ? `· 锁仓 Magic #${activeDeep.liveMagic}` : ''}
                    </span>
                  )}
                  <span className="badge">{activeDeep.family}</span>
                  {!Object.hasOwn(STRATEGY_DEEP_SPECS, activeStrategy.id) && (
                    <span className="badge">基础模板说明</span>
                  )}
                  <span className="badge">{activeStrategy.category}</span>
                  <span className="badge">默认周期 {activeStrategy.default_timeframe}</span>
                </div>
                <h1 id={modalTitleId} style={{ margin: 0, fontSize: 20, lineHeight: 1.3 }}>
                  {activeStrategy.name}
                </h1>
                <div className="strategy-modal-metaphor">「{activeDeep.metaphor}」</div>
                <div style={{ fontSize: 11.5, color: 'var(--muted)', marginTop: 4, fontFamily: 'ui-monospace, monospace' }}>
                  {activeStrategy.id} · {activeDeep.holdRhythm}
                </div>
              </div>
              <form method="dialog">
                <button
                  type="submit"
                  className="btn strategy-modal-close"
                  aria-label="关闭策略详情"
                  autoFocus
                >
                  ✕ 关闭
                </button>
              </form>
            </header>

            <div className="strategy-modal-body">
              {/* 6-KPI Arena Strip */}
              {activeArena && (
                <div className="strategy-modal-kpis">
                  <div className="strategy-kpi-box">
                    <span>夏普比率</span>
                    <strong className={activeArena.sharpe >= 1 ? 'pos' : ''}>
                      {activeArena.sharpe.toFixed(2)}
                    </strong>
                  </div>
                  <div className="strategy-kpi-box">
                    <span>6.5年累计收益</span>
                    <strong className={activeArena.retPct >= 0 ? 'pos' : 'neg'}>
                      {activeArena.retPct >= 0 ? '+' : ''}
                      {activeArena.retPct.toFixed(1)}%
                    </strong>
                  </div>
                  <div className="strategy-kpi-box">
                    <span>最大回撤</span>
                    <strong className="neg">{activeArena.mddPct.toFixed(1)}%</strong>
                  </div>
                  <div className="strategy-kpi-box">
                    <span>胜率</span>
                    <strong>{activeArena.winRatePct.toFixed(1)}%</strong>
                  </div>
                  <div className="strategy-kpi-box">
                    <span>平均盈亏比</span>
                    <strong>
                      {activeArena.payoffRatio > 0 ? `${activeArena.payoffRatio.toFixed(2)} : 1` : '--'}
                    </strong>
                  </div>
                  <div className="strategy-kpi-box">
                    <span>均持仓 / 总笔数</span>
                    <strong>
                      {formatHoldDuration(activeArena.avgHoldHours)} · {activeArena.totalTrades} 笔
                    </strong>
                  </div>
                </div>
              )}

              {/* 4-Step Visual Engine Breakdown */}
              <section>
                <h2 className="strategy-modal-sec-title">策略运行 4 步拆解（每根 K 线收盘如何决策）</h2>
                <div className="strategy-steps-grid">
                  <div className="strategy-step-card step-calc">
                    <div className="strategy-step-badge">1 · 行情进来算什么</div>
                    <p>{activeDeep.calc}</p>
                  </div>
                  <div className="strategy-step-card step-entry">
                    <div className="strategy-step-badge">2 · 什么时候开仓</div>
                    <p>{activeDeep.entry}</p>
                  </div>
                  <div className="strategy-step-card step-exit">
                    <div className="strategy-step-badge">3 · 什么时候平仓（移动止盈 / 止损）</div>
                    <p>{activeDeep.exit}</p>
                  </div>
                  <div className="strategy-step-card step-sizing">
                    <div className="strategy-step-badge">4 · 仓位与风控怎么管</div>
                    <p>{activeDeep.sizing}</p>
                  </div>
                </div>
              </section>

              {/* Why it works + Market fit & Caution */}
              <section className="strategy-modal-insights">
                <div className="strategy-insight-box is-edge">
                  <h3>为什么能赚钱（盈利来源）</h3>
                  <p>{activeDeep.edge}</p>
                  {activeGuide?.benchmark && (
                    <div className="strategy-benchmark-note">实测亮点：{activeGuide.benchmark}</div>
                  )}
                </div>
                <div className="strategy-insight-box is-risk">
                  <h3>适用行情与实盘注意事项</h3>
                  <p>
                    <strong>最适合：</strong>
                    {activeGuide?.bestFor ?? '顺势波段及规则匹配的市场状态。'}
                  </p>
                  <p style={{ marginTop: 8, color: 'var(--muted)' }}>
                    <strong>风险提示：</strong>
                    {activeGuide?.caution ?? '遵循收盘确认与风控仓位纪律，避开重大宏观数据前盲目追单。'}
                  </p>
                </div>
              </section>

              {/* Full Parameter Specs */}
              {activeStrategy.params.length > 0 && (
                <section>
                  <h2 className="strategy-modal-sec-title">
                    默认参数配置（共 {activeStrategy.params.length} 项，可在工作台自由调参）
                  </h2>
                  <div className="strategy-modal-params">
                    {activeStrategy.params.map((p) => (
                      <div key={p.name} className="guide-param-chip">
                        <span style={{ color: 'var(--muted)', fontSize: 11 }}>{p.label}</span>
                        <span style={{ fontWeight: 600, fontSize: 12.5 }}>
                          {String(p.default)}
                          <span style={{ color: 'var(--muted)', fontWeight: 400, marginLeft: 5, fontSize: 11 }}>
                            {p.name}
                            {p.min != null && p.max != null ? ` [${p.min}..${p.max}]` : ''}
                          </span>
                        </span>
                      </div>
                    ))}
                  </div>
                </section>
              )}
            </div>

            <footer className="strategy-modal-footer">
              <div style={{ display: 'flex', gap: 6 }}>
                <button
                  type="button"
                  className="btn"
                  disabled={filteredStrategies.length <= 1}
                  onClick={() => stepModal(-1)}
                >
                  ← 上一个
                </button>
                <button
                  type="button"
                  className="btn"
                  disabled={filteredStrategies.length <= 1}
                  onClick={() => stepModal(1)}
                >
                  下一个 →
                </button>
              </div>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    const s = activeStrategy;
                    const tf = (['1m', '5m', '15m', '1h', '1d'].includes(s.default_timeframe)
                      ? s.default_timeframe
                      : '1h') as WorkbenchPreset['timeframe'];
                    dialogRef.current?.close();
                    onApplyToWorkbench(buildWorkbenchPreset(s.id, tf, makeDefaultParams(s)));
                  }}
                >
                  载入工作台回测
                </button>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => {
                    const s = activeStrategy;
                    const liveTf = (['1m', '5m', '15m', '30m', '1h'].includes(s.default_timeframe)
                      ? s.default_timeframe
                      : '1h') as LiveChartPreset['timeframe'];
                    dialogRef.current?.close();
                    onApplyToLive({
                      strategy_id: s.id,
                      timeframe: liveTf,
                      params: makeDefaultParams(s),
                    });
                  }}
                >
                  打开实时看盘
                </button>
                {activeGuide?.eaFile && (
                  <>
                    <a
                      href={eaDownloadUrl(activeGuide.eaFile, 'hedging')}
                      download={activeGuide.eaFile}
                      className="btn"
                      style={{ textDecoration: 'none', color: 'var(--pos)', borderColor: 'var(--pos)' }}
                    >
                      下载锁仓 EA
                    </a>
                    <a
                      href={eaDownloadUrl(activeGuide.eaFile, 'netting')}
                      download={activeGuide.eaFile}
                      className="btn"
                      style={{ textDecoration: 'none' }}
                    >
                      下载净持仓 EA
                    </a>
                  </>
                )}
              </div>
            </footer>
          </div>
        )}
      </dialog>
    </div>
  );
}
