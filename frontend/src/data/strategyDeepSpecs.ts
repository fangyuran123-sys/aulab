import type { StrategySummary } from '../api/types';

export interface StrategyDeepSpec {
  metaphor: string;
  family: string;
  liveRole?: 'TEAM_A' | 'TEAM_B';
  liveMagic?: number;
  calc: string;
  entry: string;
  exit: string;
  sizing: string;
  edge: string;
  holdRhythm: string;
}

export interface BasicGuideHint {
  principle: string;
  bestFor: string;
  caution: string;
  eaFile?: string;
  benchmark?: string;
}

export const LIVE_TEAM_A_IDS = [
  'builtin_first2h_ib_clv_st',
  'builtin_mtf_8h_contango_qstick_st',
  'builtin_contango_tr_drift_chand',
] as const;

export const LIVE_TEAM_B_S4_IDS = [
  'builtin_smc_sweep',
  'builtin_soldiers_elder_power',
  'builtin_monthly_open_week_ib',
] as const;

export const STRATEGY_DEEP_SPECS: Record<string, StrategyDeepSpec> = {
  builtin_first2h_ib_clv_st: {
    metaphor: '早盘先划起跑线，突破后按力气大小下注，趋势不翻色不下车',
    family: '时空锚点派',
    liveRole: 'TEAM_A',
    liveMagic: 202661,
    calc: '按纽约交易日时钟（美东 17:00 换日）记录每天头 2 根 1h K 线的最高/最低价作为开盘箱体（IB）；同时计算近 6 根 K 线的收盘位置均值 CLV(6) = mean((2C-H-L)/(H-L)) 与宽幅 SuperTrend(14, 4.5)。',
    entry: '第 3 根 K 线起，收盘价首次向上冲破当日 IB 上沿且 CLV(6) > 0 做多；首次跌破 IB 下沿且 CLV(6) < 0 做空。每个交易日最多入场 1 次，持仓期不加仓不反手。',
    exit: '不设固定止盈、也不用吊灯，完全由宽幅 1h SuperTrend(14, 4.5) 反向翻色平仓。趋势走顺后 SuperTrend 线会一路上移，跌破时触发的是「移动止盈」而非亏损止损。',
    sizing: 'IAR 逆波动分位定仓（低波 0.375%/ATR、高波缩至 0.125%/ATR），再乘以 CLV 线性信念系数 [0.5, 1.0]——收线越强势越接近满额，弱信号自动减半。',
    edge: '黄金亚盘与早盘常先试探当日均衡区间，欧美资金进场掀桌子后顺势延续性极强；叠加弱信念自动轻仓，把回撤压到 S 级最低（8.5%），夏普全场第一（1.60）。',
    holdRhythm: '中线波段 · 平均持仓约 4.6 天',
  },
  builtin_mtf_8h_contango_qstick_st: {
    metaphor: '在 1h 图里自己封出 8H 大弹簧，一出手吃半个月大波段',
    family: '跨周期大浪派',
    liveRole: 'TEAM_A',
    liveMagic: 202662,
    calc: '在 1h 引擎内按交易日时钟实时拼出严格因果的 8H 大 K 线（封柱瞬间 +0h 零延迟下单）。在 8H 序列上计算短长波幅比 ATR(5)/ATR(20)、24 根 8H 均线 SMA(24)、6 根 8H 净实体和 Qstick(6) 以及 8H SuperTrend(10, 2.5)。',
    entry: '8H 封柱瞬间，满足四重共振：① 波动率升水压缩 ATR(5)/ATR(20) < 0.85；② 8H 收盘破前一根 8H 高/低点；③ 顺着 8H SMA(24) 方向；④ 近 6 根 8H 净实体同向。',
    exit: '完全忽略 1h 级别毛刺，持仓期只看 8H SuperTrend(10, 2.5) 在封柱时是否反向翻色。翻色即平仓，赚大钱时靠 8H 通道带稳稳锁住跨周利润。',
    sizing: '按 8H Wilder ATR(14) 在过去 30 根 8H 里的分位执行 IAR 逆波动定仓（0.50% × (1.5 - rank)），平静起爆时放大、高波自动缩手。',
    edge: '把绝大部分日内假突破直接过滤在门外，6.5 年仅交易约 58 笔、手续费与滑点损耗极低，盈亏比高达 5.22 倍，是组合留一法边际夏普贡献头号主力。',
    holdRhythm: '跨周大浪 · 平均持仓约 12.1 天',
  },
  builtin_contango_tr_drift_chand: {
    metaphor: '暴风雨前的安静弹簧：只等波动压低、实心推进时埋伏起爆',
    family: '压缩发射台派',
    liveRole: 'TEAM_A',
    liveMagic: 202663,
    calc: '计算 1h 短长波动率比 ATR(5)/ATR(20)、48 小时均线 SMA(48)、以及近 10 根 K 线的真实波幅实体效率 Σ(C-O)/ΣTR（净位移除以总路程）。',
    entry: '必须先处于波动率升水压缩态 ATR(5)/ATR(20) < 0.85（避开刚暴涨暴跌完的尖峰期），同时收盘破前一根高低点、顺应 SMA(48) 且 10 期实体效率 ≥ 0.35 才开仓；每交易日限 1 笔。',
    exit: '纯 5.0 ATR 对称收盘吊灯（chandelier_stop）：记录入场后最有利的收盘极值，回撤满 5.0×ATR(14) 收盘即平仓。持仓期不理会反向信号，专心跑完主趋势。',
    sizing: '100 周期 IAR 逆波动分位定仓（0.25% × (1.5 - rank)），在波动最安静的起爆点天然获得窄止损与高赔率。',
    edge: '避开了追高杀跌的波动率尖峰期，在 2021 震荡年和 2022 暴力加息年都表现极稳，且在 XAU / OTC / COMEX GC / 沪金 AU 四个市场全正收益。',
    holdRhythm: '中线波段 · 平均持仓约 3.9 天',
  },
  builtin_smc_sweep: {
    metaphor: '专盯机构“向下插针扫止损再强势收回”的流动性陷阱',
    family: '微结构扫荡派',
    liveRole: 'TEAM_B',
    liveMagic: 202671,
    calc: '计算快慢趋势线 EMA(30) / EMA(100) 锚定大方向，滚动记录前 15 根 K 线的摆动高点与摆动低点，配 Wilder ATR(14) 作为结构止损与吊灯标尺。',
    entry: '多头顺势（EMA30 > EMA100 且收盘在 EMA100 上方）时，若某根 K 线盘中刺破前 15 根低点（扫掉散户止损）但收盘强势拉回低点上方并收阳，立刻顺势做多；空头完全对称。',
    exit: '开仓时把初始结构止损紧贴插针极值外 2.0 ATR（亏钱砍得极快）；走顺后切换为盘中极值回撤 5.5 ATR 的收盘确认吊灯跟踪止盈，不设固定天花板。',
    sizing: '单策略默认按固定手数或 ATR 风险预算；在 B 组 S4 锁仓 EA 中统一升级为 IAR 逆波动 0.04 步长动态定仓。',
    edge: '黄金是全球最爱“插针洗止损再走真方向”的品种。SMC 扫荡不追突破，反而等别人止损盘被打光后再上车，与纯趋势策略相关性仅 ~0.52，2025–2026 高波插针行情爆发力极强。',
    holdRhythm: '中线波段 · 平均持仓约 3–5 天',
  },
  builtin_soldiers_elder_power: {
    metaphor: '三步齐步走 + 推土机能量表，空头还配更紧的安全绳防 V 反',
    family: '实体动能派',
    liveRole: 'TEAM_B',
    liveMagic: 202672,
    calc: '计算 Alexander Elder 多空净能量：对 (High + Low - 2×EMA13) / ATR(14) 做 10 期平滑；同时监测连续 3 根 K 线的实体长度与前 20 根高低极值。',
    entry: '连续 3 根同向递进大实体（每根实体 ≥ 0.35 ATR 且步步新高/新低）、收盘突破前 20 根极值，且 10 期平滑 Elder 净能量同向超过 ±0.25 才确认机构持续推力入场。',
    exit: '非对称 5L / 3S 收盘吊灯：多头给 5.0 ATR 宽容度吃慢牛，空头收紧至 3.0 ATR 防黄金急跌后的暴力 V 型反抽；若出现反向三兵信号也可直接反手。',
    sizing: '100 周期 IAR 逆波动分位定仓（0.25% × (1.5 - rank)），单笔上限 20 手。',
    edge: '精准匹配黄金“慢涨急跌”的不对称微结构，三连实心推进过滤掉单根假拉升，盈亏比达 2.68，最大回撤不到 10%。',
    holdRhythm: '中短波段 · 平均持仓约 2.7 天',
  },
  builtin_monthly_open_week_ib: {
    metaphor: '先看大资金月初 5 天定下本月基调，破箱体就顺势跟进',
    family: '时空锚点派',
    liveRole: 'TEAM_B',
    liveMagic: 202673,
    calc: '严格按 XAU 交易日把每个自然月前 5 个完整交易日的最高价与最低价汇总，锁死为当月机构初始平衡区间（Monthly Opening-Week IB）。',
    entry: '当月第 6 个交易日起，1h 收盘首次向上穿越月度首周上沿做多，首次跌破下沿做空。全月只围绕这两条机构日历锚点交易，极低换手。',
    exit: '对称 5.0 ATR 收盘吊灯移动跟踪止盈/止损；若后续出现反向月度箱体破位信号则直接反手。',
    sizing: '100 周期 IAR 逆波动分位定仓（0.25% × (1.5 - rank)）。',
    edge: '吃的是全球黄金 ETF、基金与央行月初再平衡资金流带来的月度方向性惯性，一年仅出手约 26 次，与常规技术指标相关性 < 0.52，四交易所全正收益。',
    holdRhythm: '中线波段 · 平均持仓约 3.5 天',
  },
  builtin_chande_qstick_trend: {
    metaphor: '10 小时净力拔河：只信实心砖块，不信上下乱扫的长影线',
    family: '实体动能派',
    calc: '计算 Tushar Chande Qstick(10)：近 10 根小时 K 线 (Close - Open) 均值除以 Wilder ATR(14)，衡量每小时多空净实体推进强度；配 SMA(48) 方向中枢。',
    entry: '|Qstick/ATR| > 0.25、当前收盘破前一根高/低点且价格顺着 SMA(48) 方向，当日未开过仓即入场。零 Donchian 依赖。',
    exit: '对称 5.0 ATR 收盘吊灯移动锁利；若持仓期间触发反向入场信号也可直接反手平仓。',
    sizing: '100 周期 IAR 逆波动分位定仓（0.25% × (1.5 - rank)），平静放量、狂暴缩手。',
    edge: '机构真建仓时会留下连续实心实体，而假突破多为长影线。剔除影线噪音后顺势吃大段，6.5 年累计收益 +263.5% 位居 S 级榜首。',
    holdRhythm: '中短波段 · 平均持仓约 2.7 天',
  },
  builtin_mtf_6h_calm_qstick_st: {
    metaphor: '6 小时冷静大趋势：市场不躁动时上车，靠 6H 通道坐稳波段',
    family: '跨周期大浪派',
    calc: '在 1h 引擎内按交易日时钟原生封柱 6H K 线（+0h 零延迟），计算 6H ATR(14) 及其前 30 根中位数、6H SMA(20)、14 根 6H 净实体和与 6H SuperTrend(14, 3.0)。',
    entry: '6H 封柱时必须处于冷静波动期（6H ATR ≤ 前 30 根中位数），叠加 6H 收盘破前一根 6H 极值、顺应 SMA(20) 且 14 根 6H 净实体同向即入场。',
    exit: '零吊灯，持仓期只看 6H SuperTrend(14, 3.0) 反向翻色离场，不被 1h 级别震荡洗下车。',
    sizing: '6H 30 周期 IAR 逆波动分位定仓（0.50% × (1.5 - rank)）。',
    edge: '用 6H 周期把日内杂波压平，同时用中位数冷静门控避开高波动追高，盈亏比 2.88、盈利因子 2.39。',
    holdRhythm: '跨周大浪 · 平均持仓约 10.9 天',
  },
  builtin_bop_vr4_commitment: {
    metaphor: '实心占比 + 拒绝醉汉走路测谎仪：确认真单边才出手',
    family: '实体动能派',
    calc: '计算 10 周期 Livshin 力量平衡均值 BOP = mean((C-O)/(H-L))，以及 48 小时 Lo-MacKinlay 方差比 VR(4)（检验 4 小时收益方差是否显著大于 1 小时方差的 4 倍）。',
    entry: '|BOP| > 0.30（几乎无废影线）、VR(4) > 1.10（统计确认走势在持续加速而非随机漫步）、收盘破前一根高低与 10 根前收盘，每交易日限 1 笔。',
    exit: '对称 5.0 ATR 收盘吊灯移动平仓，或触发反向入场信号直接反手。',
    sizing: '100 周期 IAR 逆波动分位定仓（0.25% × (1.5 - rank)）。',
    edge: 'VR(4) 像行情测谎仪一样专门拦住无方向横盘期，2022 加息熊市仍逆势赚 +10.8%，固定手数下也非常抗打。',
    holdRhythm: '中线波段 · 平均持仓约 3.6 天',
  },
  builtin_range_filter_pullback: {
    metaphor: '上台阶不追高，等价格回踩阶梯企稳后再迈下一步',
    family: '压缩发射台派',
    calc: '由双平滑 Range Filter(14, 4.25) 与 EMA(150) 确立主趋势和慢阶梯线 s2，再配 BB(21, 1.0)+ATR(5) 构造快阶梯支撑带 s1。',
    entry: '主趋势向上（dir2=1 且收盘 > EMA150 且收盘 > s2）时，不追突破，等某根 K 线最低价回踩触及 s1 或 s2 附近 ±0.5 ATR 且当根收阳企稳后右侧入场；空头对称。',
    exit: '4.5 ATR 收盘吊灯移动跟踪止盈；触发止损后进入 16 根 K 线冷却期，冷却期内必须创出 16 根新高/新低才允许同向重入，专治连环止损。',
    sizing: '标准 ATR 风险预算定仓（每 1 ATR 风险占权益 0.25%，也可调至 0.50% 或固定手数）。',
    edge: '是从“小科比 7 合 1”剥离冗余三线重构而来：放弃滞后追高改等回踩，交易笔数减少 37%，把夏普从原版 0.18 抬升到 S 级队列。',
    holdRhythm: '中短波段 · 平均持仓约 2.7 天',
  },
  builtin_calm_atr_qstick: {
    metaphor: '低水位起飞的 Qstick：只在市场最安静的 35% 时段发射',
    family: '压缩发射台派',
    calc: '在 #1 Chande Qstick(10) 与 SMA(48) 基础上，额外维护过去 100 根相对波幅 ATR(14)/Close 的历史排位。',
    entry: '满足 Qstick/ATR > 0.25、破前 Bar 高低点、顺 SMA(48) 的同时，强制要求当前相对波幅排位 ≤ 35%（平静压缩发射台）才允许开仓。',
    exit: '对称 5.0 ATR 收盘吊灯平仓，或反向信号触发反手。',
    sizing: '100 周期 IAR 逆波动分位定仓（0.25% × (1.5 - rank)）。',
    edge: '天然避开 2022 宏观剧震期的冲动追单，专吃震荡收口后的第一波加速，在 XAU / OTC / GC / AU 四交易所原生全赚。',
    holdRhythm: '中线波段 · 平均持仓约 3.4 天',
  },
  builtin_session_risk_momentum: {
    metaphor: '只在欧美菜市场最热闹的 9 小时里做突破生意',
    family: '时空锚点派',
    calc: '盯紧 UTC 07:00–16:00（北京时间 15:00–24:00 伦敦至纽约重叠主力盘），计算前 12 根 K 线最高/最低价、EMA(120) 及其 6 根斜率。',
    entry: '仅在欧美主力时段内，收盘突破前 12 根高/低点，且价格顺着向上/向下的 EMA(120) 斜率即入场；亚盘清淡时段一律不发新单。',
    exit: '进场立刻挂 2.5 ATR 初始保护止损；走顺后无缝切换为盘中极值回撤 5.5 ATR 跟踪线平仓，时段内出现反向突破亦可反手。',
    sizing: '标准 ATR 风险预算定仓（默认每 1 ATR 占权益 0.25%）。',
    edge: '黄金 70% 以上的有效趋势发生在欧美重叠盘，避开亚盘流动性枯竭期的假突破后，盈亏比高达 3.30。',
    holdRhythm: '中长波段 · 平均持仓约 6.2 天',
  },
  builtin_mtf_6h_stoch_lock_st: {
    metaphor: '高位钝化不是要见顶，而是强到根本跌不动',
    family: '跨周期大浪派',
    calc: '在 1h 引擎内原生封柱 6H K 线，计算 6H 14 周期原始随机指标 %K(14)、6 根 6H CLV 与 6H SuperTrend(14, 3.0)。',
    entry: '散户看到 %K ≥ 80 总想摸顶做空，它反其道而行：专等 6H %K 首次连续 3 根死死锁在 ≥ 80（或 ≤ 20）且前一根尚未锁死，同时 6H CLV(6) 同向时顺势追击。',
    exit: '零吊灯，持仓后完全由 6H SuperTrend(14, 3.0) 反向翻色离场。',
    sizing: '6H 30 周期 IAR 逆波动分位定仓（0.50% × (1.5 - rank)）。',
    edge: '专门收割“逆势抄顶摸底者止损盘”推出来的加速主升浪，与常规均线/突破策略相关性很低，盈亏比达 3.22。',
    holdRhythm: '跨周大浪 · 平均持仓约 9.9 天',
  },
  builtin_clv_tr_drift: {
    metaphor: '每根 K 线都收在天花板、且几乎不走回头路才上车',
    family: '实体动能派',
    calc: '双微结构因子：10 根收盘位置均值 CLV = mean((2C-H-L)/(H-L))，以及 10 根净实体占累计真实波幅比 |Σ(C-O)/ΣTR|。',
    entry: '要求 |CLV| > 0.40（持续收在极值附近）、路径效率 ≥ 0.40（几乎没有上下拉锯废话）、收盘破前一根高低点，每交易日限 1 笔。',
    exit: '对称 5.0 ATR 收盘吊灯移动锁利，或触发反向入场信号直接反手。',
    sizing: '100 周期 IAR 逆波动分位定仓（0.25% × (1.5 - rank)）。',
    edge: '过滤门槛极严，6.5 年仅做 98 笔高质量单边漂移，盈亏比高达 4.34、盈利因子 2.75，极耐高摩擦。',
    holdRhythm: '中线波段 · 平均持仓约 4.0 天',
  },
  builtin_coppock_symmetric_trend: {
    metaphor: '双周期速度计过零轴就冲，速度一归零立刻主动下车',
    family: '时空锚点派',
    calc: '把 14 期与 11 期涨跌幅（ROC）相加后再做 10 期加权均线 WMA 形成 Coppock 速度曲线，配 EMA(150) 宏观方向过滤。',
    entry: 'Coppock 曲线上穿零轴且收盘在 EMA(150) 上方做多；下穿零轴且在 EMA(150) 下方做空。',
    exit: 'S 级里唯一带“指标归零主动平仓”的短线策略：除 2.5 ATR 初始硬损与 5.0 ATR 吊灯外，只要 Coppock 曲线回穿零轴立刻主动平仓不恋战。',
    sizing: '标准 ATR 风险预算定仓（每 1 ATR 占权益 0.25%）。',
    edge: '出手干脆、基本不过周末，均持仓仅 20.6 小时，适合偏好短平快节奏的交易者。',
    holdRhythm: '短线波段 · 平均持仓约 0.9 天',
  },
  builtin_kobe_7in1: {
    metaphor: '三根同源波动阶梯同时亮灯才追单（原始对照基线）',
    family: '指标叠加对照',
    calc: '1:1 复刻三组公开阶梯线：四合1 BB(21,1)+ATR(5)、四合2 Range Filter(20,3.5)、四合3 DonovanWall Range Filter(14,2.618)+Cond_EMA(2)。',
    entry: '三条趋势线方向首次全部同时转多做多、首次同时转空做空，可选叠加 EMA(60) 过滤。',
    exit: '默认三线不再同向即平仓/反手，或开启 ATR 初始止损与吊灯出场。',
    sizing: '默认固定手数（亦可选 ATR 风险预算）。',
    edge: '三线底层高度同源，等全部亮灯往往偏滞后且 6.5 年换手高达 813 笔；在 AuLab 中主要作为“重构前 vs 重构后（Range Filter 阶梯回踩 / 3合1）”的实测对照基线。',
    holdRhythm: '高频波段 · 6.5 年约 813 笔',
  },
  builtin_mtf_1d_wick_sar: {
    metaphor: '在 1h 图里坐日线大船，用抛物线 SAR 加速收紧锁利',
    family: '跨周期大浪派',
    calc: '1h 引擎内按交易日时钟原生封柱 1d 日线（+0h 零延迟），计算日线 SMA(20)、ATR(14) 与抛物线加速止损 Parabolic SAR。',
    entry: '日线封柱突破前一日极值并顺应日线 SMA(20) 方向即入场，零 Donchian、零 Chandelier。',
    exit: '采用贴合日线影线极值的 Parabolic SAR 加速跟踪离场：趋势越走越快，SAR 加速上收把利润越锁越紧。',
    sizing: '日线 IAR 逆波动分位定仓。',
    edge: '全 4 交易所（XAU / OTC / COMEX GC / 沪金 AU）3 倍成本全赚，日线视角与小时级策略高度错峰。',
    holdRhythm: '长线日级 · 平均持仓 1–3 周',
  },
  builtin_mtf_8h_ehlers_rvi_sar: {
    metaphor: '8 小时相对活力指数 + 抛物线加速锁利，零吊灯零 SuperTrend',
    family: '跨周期大浪派',
    calc: '1h 内原生封柱 8H K 线，计算 John Ehlers 相对活力指数 RVI（对称加权净实体 ÷ 对称加权振幅）及其信号线，配 8H Parabolic SAR。',
    entry: '8H RVI 上穿/下穿信号线并与 8H 趋势方向共振时入场。',
    exit: '采用 8H Parabolic SAR 加速跟踪平仓，完全脱离吊灯与 SuperTrend 家族。',
    sizing: '8H IAR 逆波动分位定仓。',
    edge: '信号引擎（RVI 活力）与离场引擎（Parabolic SAR）双双区别于常规趋势腿，适合做组合去相关增强。',
    holdRhythm: '跨周大浪 · 平均持仓约 8–12 天',
  },
  builtin_mtf_12h_dual_clv_wicksar: {
    metaphor: '半日双柱收盘压迫确认，抛物线 SAR 护航',
    family: '跨周期大浪派',
    calc: '1h 内原生封柱 12H K 线，连续检验 2 根 12H K 线的收盘位置 CLV 与影线结构，配 12H Parabolic SAR。',
    entry: '连续 2 根 12H K 线均强势收在极值侧并破位即入场。',
    exit: '12H Wick-SAR 抛物线加速离场，趋势加速时自动收紧保护。',
    sizing: '12H IAR 逆波动分位定仓。',
    edge: '半日级别换手极低，对高滑点极具免疫力，是大组合五周期六核精简版的关键长周期锚。',
    holdRhythm: '跨周长波 · 平均持仓约 10–15 天',
  },
  builtin_mtf_1d_dual_clv_wicksar: {
    metaphor: '连收两日收盘强势压迫，日线抛物线吃年度主浪',
    family: '跨周期大浪派',
    calc: '1h 内原生封柱 1d 日线，检验连续 2 个交易日收盘位置 CLV 共振与日线 Parabolic SAR。',
    entry: '连续 2 根日线强势收在高低极值附近并确认破位时顺势进场。',
    exit: '日线 Wick-SAR 抛物线离场，不设固定止盈，专吃年度级大趋势。',
    sizing: '日线 IAR 逆波动分位定仓。',
    edge: '极低换手与日线结构过滤掉 90% 的盘中噪声，是跨市场最稳健的宏观锚点之一。',
    holdRhythm: '长线日级 · 平均持仓 2–4 周',
  },
  builtin_london_ny_momentum: {
    metaphor: '伦敦纽约重叠盘主力破位，专抓流动性最猛的那几小时',
    family: '时空锚点派',
    calc: '按 UTC 时钟锁死伦敦至纽约主力流动时段，结合近期区间突破、趋势过滤与 Wilder ATR(14)。',
    entry: '仅在欧美主力时段收盘有效突破前 N 根高低点且顺应大趋势时入场，亚盘清淡期严格静默。',
    exit: '初始 ATR 保护止损 + 宽幅 ATR 吊灯移动止盈，让欧美主升浪充分奔跑。',
    sizing: 'ATR 动态风控定仓或固定手数，支持单图 0.04 手实盘运行。',
    edge: '避开黄金亚盘窄幅假突破，把筹码集中在欧美真实大资金定价时段，OTC 样本外持续强势。',
    holdRhythm: '中短波段 · 平均持仓约 2–5 天',
  },
  builtin_supertrend_iar_trend: {
    metaphor: '原生 SuperTrend 翻色就跟，7 年全正的经典极简框架',
    family: '趋势跟踪派',
    calc: '以 HL2 中价 ± 3.0×ATR(10) 构造经典 SuperTrend 状态机，配 SMA(48) 方向中枢与 100 周期 ATR 分位。',
    entry: 'SuperTrend(10, 3.0) 发生多空翻色且收盘顺应 SMA(48) 时入场，每交易日限 1 笔。',
    exit: '原生 SuperTrend 反向翻色平仓，叠加 5.0L / 3.0S 初始保护止损，彻底脱离吊灯。',
    sizing: '100 周期 IAR 逆波动分位定仓。',
    edge: '零 Donchian、零吊灯，逻辑极其纯粹，达成 7/7 年全正与全 5 宏观周期正收益。',
    holdRhythm: '中线波段 · 平均持仓约 3–5 天',
  },
  builtin_calm_l1_median_st: {
    metaphor: '用中位数代替均线防插针带偏，冷静期突破 + SuperTrend 护航',
    family: '压缩发射台派',
    calc: '用抗极值异常点的滚动中位数（L1 Median）替代普通均线，叠加低波冷静分位过滤与宽 SuperTrend。',
    entry: '市场处于低波冷静区且收盘站稳滚动中位数并破位时顺势入场。',
    exit: '宽幅 SuperTrend 翻转离场，不设固定止盈。',
    sizing: 'IAR 逆波动分位定仓。',
    edge: '普通均线会被一根非农长针拉歪，而 L1 中位数对单根异常针完全免疫。',
    holdRhythm: '中线波段 · 平均持仓约 3–6 天',
  },
  builtin_contango_tr_drift_st: {
    metaphor: '波动率升水压缩 + 实体效率，换装 SuperTrend 翻转离场',
    family: '压缩发射台派',
    calc: '与 #5 同源入场引擎（ATR5/ATR20 < 0.85 升水压缩 + 10 期 TR 实体效率 ≥ 0.35 + SMA48），但离场替换为 SuperTrend。',
    entry: '升水压缩态下收盘破前 Bar 极值、顺 SMA(48) 且实体效率达标入场。',
    exit: '零吊灯，由 SuperTrend 反向翻色平仓，减少宽吊灯在顶部回吐。',
    sizing: '100 周期 IAR 逆波动分位定仓。',
    edge: '在保留低波发射台优势的同时提供与吊灯版不同的出场节奏。',
    holdRhythm: '中线波段 · 平均持仓约 3–5 天',
  },
  builtin_ehlers_rvi_vigor: {
    metaphor: '对称加权活力指数：看每根 K 线是真有力还是虚晃一枪',
    family: '实体动能派',
    calc: '计算 John Ehlers 1h 相对活力指数 RVI（对开收盘净位移与高低振幅做 4 根对称加权平滑）与趋势过滤。',
    entry: 'RVI 与信号线共振且顺势破位时入场，每交易日限 1 笔。',
    exit: '对称 5.0 ATR 收盘吊灯移动锁利。',
    sizing: '100 周期 IAR 逆波动分位定仓。',
    edge: '比传统 RSI 更早感知 K 线内部收盘推力衰减与启动。',
    holdRhythm: '中短波段 · 平均持仓约 2–4 天',
  },
  builtin_tr_drift_parabolic_sar: {
    metaphor: '10 期实心漂移入场 + 抛物线 SAR 加速收紧锁利',
    family: '实体动能派',
    calc: '计算 10 周期净实体真实波幅效率 Σ(C-O)/ΣTR 与 Parabolic SAR 加速跟踪线。',
    entry: '实体效率突破阈值、破前 Bar 极值并顺应趋势方向时入场。',
    exit: 'Parabolic SAR 加速翻转离场，趋势越陡止损线跟得越紧。',
    sizing: 'IAR 逆波动分位定仓。',
    edge: '用抛物线 SAR 替代固定宽度吊灯，在行情尾段暴冲时能留住更高比例浮盈。',
    holdRhythm: '中短波段 · 平均持仓约 2–4 天',
  },
  builtin_vr4_tr_drift: {
    metaphor: '方差比测谎仪 + 10 期实心效率，双重过滤震荡假动作',
    family: '实体动能派',
    calc: '结合 48 小时 Lo-MacKinlay 方差比 VR(4) 与 10 期净实体真实波幅效率，配非对称 5L/3S 吊灯。',
    entry: 'VR(4) > 1.10 确认单边持续态且 10 期实体效率同向达标、破位入场。',
    exit: '5.0L / 3.0S 非对称收盘吊灯平仓，空头收紧防急跌反抽。',
    sizing: '100 周期 IAR 逆波动分位定仓。',
    edge: '统计持续性 + 实体效率双过滤，显著降低震荡期无效出手。',
    holdRhythm: '中线波段 · 平均持仓约 3–4 天',
  },
};

/**
 * Resolve rich 4-step operational explanation for ANY of the 73 strategies,
 * combining hand-authored deep specs with deterministic param/description derivation.
 */
export function resolveStrategyDeepSpec(
  s: StrategySummary,
  guide?: BasicGuideHint,
): StrategyDeepSpec {
  const exact = STRATEGY_DEEP_SPECS[s.id];
  if (exact) return exact;

  const text = `${s.name} ${s.description} ${guide?.principle ?? ''}`;
  const paramNames = new Set(s.params.map((p) => p.name.toLowerCase()));
  const findParam = (keys: string[]) =>
    s.params.find((p) => keys.some((k) => p.name.toLowerCase().includes(k)));

  const trailP = findParam(['trail', 'chandelier', 'stop_mult']);
  const stopP = findParam(['stop_atr', 'sl_atr', 'stop_loss']);
  const tpP = findParam(['tp', 'take_profit', 'target']);
  const stP = findParam(['st_mult', 'exit_width', 'supertrend']);
  const riskP = findParam(['risk_pct']);
  const reentryP = findParam(['reentry', 'cooldown']);

  const isReversion =
    s.category.includes('回归') || /回归|超买|超卖|reversion|exhaustion|rsi/i.test(text);
  const isIntraday =
    s.category.includes('日内') || s.category.includes('时段') || /日内|orb|时段|session/i.test(text);
  const isSar = /sar|抛物线/i.test(text);
  const isSt = /supertrend/i.test(text) || Boolean(stP);
  const isIar = /iar|逆波动/i.test(text);

  const family = isReversion
    ? '均值回归派'
    : isIntraday
      ? '时段与日内突破派'
      : /波动|atr|keltner|bollinger|donchian|channel|mad|chop/i.test(text)
        ? '通道与波动突破派'
        : '经典趋势与动量派';

  const metaphor = isReversion
    ? '橡皮筋拉得太满必回弹：专等极端偏离后的回归修复'
    : isIntraday
      ? '盯准固定交易时段的关键高低点，放量破位就跟'
      : isSt
        ? '跟着波动率通道线顺势骑趋势，通道翻色再下车'
        : '顺着主趋势动量上车，用移动跟踪线截断亏损、放飞利润';

  const calc =
    guide?.principle ||
    s.description ||
    `每根 ${s.default_timeframe} K 线收盘后，按默认参数更新指标状态并计算趋势方向与 ATR 波动尺度。`;

  const entry = isReversion
    ? `当价格偏离中枢达到阈值进入超买/超卖极值区、且收盘出现企稳或反转确认时，在下一根 ${s.default_timeframe} 开盘逆势入场。`
    : `当核心趋势/动量指标同向确认并触发有效突破或回踩企稳条件时，在下一根 ${s.default_timeframe} K 线开盘顺势入场（严格防未来函数）。`;

  let exit: string;
  if (isSar) {
    exit = '采用 Parabolic SAR 抛物线加速止损线离场：行情走顺时止损线随趋势加速贴近价格，反转触线即完成移动止盈或止损。';
  } else if (isSt) {
    const w = stP ? `${String(stP.default)} ATR` : '动态 ATR';
    exit = `采用 SuperTrend（${w}）通道翻转离场：不设固定止盈，趋势延续时跟踪带持续保护利润，收盘反向翻色即平仓。`;
  } else if (trailP || stopP || tpP) {
    const parts: string[] = [];
    if (stopP) parts.push(`初始保护止损 ${String(stopP.default)}（${stopP.label}）`);
    if (trailP) parts.push(`${String(trailP.default)} 倍 ATR 吊灯移动跟踪（赚钱时自动抬高为移动止盈）`);
    if (tpP) parts.push(`目标止盈 ${String(tpP.default)}（${tpP.label}）`);
    if (reentryP) parts.push(`止损后触发 ${String(reentryP.default)} 根冷却过滤`);
    exit = `${parts.join('；')}。所有出场均严格按已收盘 K 线确认执行。`;
  } else if (isReversion) {
    exit = '价格回归至均值中枢或触发反向极端信号时主动止盈平仓，同时保留风控止损防单边极端行情。';
  } else {
    exit = '不猜顶部，由反向趋势信号或波动率移动跟踪线触发平仓——亏钱时截断止损，大行情走顺后即为移动止盈。';
  }

  const sizing = isIar
    ? '采用 IAR 逆波动分位定仓：市场平静时自动放大仓位、剧烈波动时自动压缩风险预算，防止单一高波时段主导全年回撤。'
    : riskP
      ? `按 ATR 动态风险预算定仓（默认每 1 ATR 占净值 ${String(riskP.default)}%），把高波与低波行情的单笔风险拉齐。`
      : paramNames.has('lots')
        ? '默认按配置手数下单，可在工作台或 EA 中切换为 ATR 风险预算动态定仓。'
        : '按账户可用保证金与策略风控规则动态计算下单手数，受最大仓位与保证金上限保护。';

  const edge =
    guide?.bestFor
      ? `核心收益来自「${guide.bestFor}」。通过规则化入场过滤噪音，并依靠不对称盈亏比或高胜率均值回归获取正期望。`
      : '通过严格因果的收盘信号过滤盘中毛刺，借助纪律化的止损与跟踪出场积累长期正期望。';

  const holdRhythm = isIntraday
    ? '日内至短波段 · 典型持仓数小时至 2 天'
    : isReversion
      ? '短线均值回归 · 典型持仓数小时至 1.5 天'
      : s.default_timeframe === '1d'
        ? '中长线日级 · 典型持仓数天至数周'
        : '中短波段 · 典型持仓约 1–5 天';

  return {
    metaphor,
    family,
    calc,
    entry,
    exit,
    sizing,
    edge,
    holdRhythm,
  };
}
