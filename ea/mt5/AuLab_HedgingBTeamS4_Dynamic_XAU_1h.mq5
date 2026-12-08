//+------------------------------------------------------------------+
//|                         AuLab_HedgingBTeamS4_Dynamic_XAU_1h.mq5  |
//|  AuLab 3合1动态锁仓 B组 S4 互补主控EA (Hedging原生 · 绝不碰手工单)|
//|  Leg 1 (Base+1): SMC 流动性扫荡 (EMA30/100 + 2ATR初损 + 5.5吊灯) |
//|  Leg 2 (Base+2): 三兵 Elder 多空能量 (5L/3S 非对称收盘吊灯)       |
//|  Leg 3 (Base+3): 月度首周初始平衡突破 IB (5.0 ATR 对称收盘吊灯)   |
//|  7/7全正 · 动态IAR 0.04步长 · 单腿灾备硬损 · 离线非农防线         |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "2.10"
#property description "AuLab 3合1动态锁仓 B组S4 (Hedging原生 · 绝不碰手工单 · SMC扫流动性 + 三兵Elder + 月度首周IB · 7/7全正)"

#include <Trade/Trade.mqh>

//--- 1. 动态仓位与三腿设置 (默认适配 $10,000 / 100x / 0.04步长 锁仓账户)
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 宿主图表周期 (固定 H1)
input bool            InpUseDynamicSizing      = true;         // true=动态IAR风险定仓(按券商步长自动扩缩); false=固定手数
input double          InpRiskScale             = 1.00;         // 动态风险倍率 (1.00=稳健0.25%/腿; 1.40=进取0.35%/腿)
input double          InpFixedLotsPerLeg       = 0.04;         // 单腿固定手数 (仅关闭动态定仓时生效)
input double          InpMaxLotsPerLeg         = 0.12;         // 单腿最大手数上限 ($10k建议0.12; $100k可调至1.00)
input double          InpMaxTotalLots          = 0.24;         // 三腿累计总持仓上限 ($10k稳健0.24; $100k可调至2.00)
input bool            InpEnableLeg1_SmcSweep   = true;         // 启用腿1 (Base+1): SMC 流动性扫荡 (EMA30/100 + 5.5ATR吊灯)
input bool            InpEnableLeg2_Soldiers   = true;         // 启用腿2 (Base+2): 三兵 Elder 多空能量 (5L/3S 非对称吊灯)
input bool            InpEnableLeg3_MonthlyIb  = true;         // 启用腿3 (Base+3): 月度首周 5 日初始平衡突破 (5.0ATR吊灯)

//--- 2. 单腿服务端灾害硬止损 & 离线宏观守卫 (零外部网络依赖)
input double          InpCatastropheSlAtr      = 8.0;          // 每腿独立服务端灾害硬止损 (ATR14倍数, 0=关闭; 平时由收盘线平仓)
input double          InpMaxLossUsdPerLeg      = 600.0;        // 单腿服务端绝对兜底上限 (USD, 0=不限; 与ATR硬损取更紧者)
input bool            InpBlockNfpWindow        = true;         // 每月首周五非农前后禁开新仓 (美东 07:30-09:00，不影响持仓平仓)
input bool            InpBlockMondayOpen       = true;         // 周一开盘首小时薄流动性禁开新仓 (美东周日 18:00-19:00)
input int             InpBrokerUtcOffsetHours  = 2;            // 券商服务器相对 UTC 偏移 (冬令时+2 / 夏令时+3 / 纯UTC填0)

//--- 3. 锁仓 Magic 隔离与可视化 (手工单 Magic=0，EA 绝对不触碰手工单！)
input ulong           InpMagicNumber           = 202670;       // B组锁仓主Magic基数 (三腿隔离为 202671/202672/202673，禁止填0)
input int             InpMaxSpreadPoints       = 80;           // 开仓最大允许点差 (Points, 0=不限; 平仓永不受限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示左上角暗色中文锁仓总控 HUD
input bool            InpShowChartLines        = true;         // 图表绘制三腿离场参考线与月度箱体线

//--- Global runtime state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
bool                    g_indReady       = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastHudTs      = 0;
string                  g_macroStatusTxt = "绿灯常规";

//--- Latest shared H1 indicator snapshot
double                  g_atr14          = 0.0;
double                  g_iarRank1h      = 0.5;
double                  g_ema30          = 0.0;
double                  g_ema100         = 0.0;
double                  g_smcBias        = 0.0;
double                  g_elderNetPower  = 0.0;
double                  g_mIbHigh        = 0.0;
double                  g_mIbLow         = 0.0;
bool                    g_mIbReady       = false;

//--- Per-leg signals & ticket-keyed trailing state (real positions read directly from MT5!)
int                     g_legSignal[3]   = {0, 0, 0};
double                  g_smcInitSlHint  = 0.0;

ulong                   g_l1Ticket       = 0;
double                  g_l1InitSl       = 0.0;
double                  g_l1Extreme      = 0.0;
double                  g_l1StopLine     = 0.0;

ulong                   g_l2Ticket       = 0;
double                  g_l2PeakClose    = 0.0;
bool                    g_l2PeakReady    = false;
double                  g_l2StopLine     = 0.0;

ulong                   g_l3Ticket       = 0;
double                  g_l3PeakClose    = 0.0;
bool                    g_l3PeakReady    = false;
double                  g_l3StopLine     = 0.0;

//+------------------------------------------------------------------+
//| Magic routing & state persistence                                |
//+------------------------------------------------------------------+
ulong LegMagic(const int idx)
{
   return InpMagicNumber + (ulong)(idx + 1);
}

string LegComment(const int idx)
{
   if(idx == 0) return StringFormat("AuLab_BTeamS4_L1_SMC_%I64u", LegMagic(0));
   if(idx == 1) return StringFormat("AuLab_BTeamS4_L2_SLD_%I64u", LegMagic(1));
   return StringFormat("AuLab_BTeamS4_L3_MIB_%I64u", LegMagic(2));
}

string GvKey(const string suffix)
{
   string env = (MQLInfoInteger(MQL_TESTER) != 0) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_HedgeS4_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

string HudPrefix()
{
   return StringFormat("AuLabHdgS4_%I64u_", InpMagicNumber);
}

void SaveAuxState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("L1Tk"),    (double)g_l1Ticket);
   GlobalVariableSet(GvKey("L1Init"),  g_l1InitSl);
   GlobalVariableSet(GvKey("L1Ext"),   g_l1Extreme);
   GlobalVariableSet(GvKey("L1Stop"),  g_l1StopLine);
   GlobalVariableSet(GvKey("L2Tk"),    (double)g_l2Ticket);
   GlobalVariableSet(GvKey("L2Pk"),    g_l2PeakClose);
   GlobalVariableSet(GvKey("L2PkRdy"), g_l2PeakReady ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("L2Stop"),  g_l2StopLine);
   GlobalVariableSet(GvKey("L3Tk"),    (double)g_l3Ticket);
   GlobalVariableSet(GvKey("L3Pk"),    g_l3PeakClose);
   GlobalVariableSet(GvKey("L3PkRdy"), g_l3PeakReady ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("L3Stop"),  g_l3StopLine);
}

void LoadAuxState()
{
   if(GlobalVariableCheck(GvKey("L1Tk")))    g_l1Ticket    = (ulong)GlobalVariableGet(GvKey("L1Tk"));
   if(GlobalVariableCheck(GvKey("L1Init")))  g_l1InitSl    = GlobalVariableGet(GvKey("L1Init"));
   if(GlobalVariableCheck(GvKey("L1Ext")))   g_l1Extreme   = GlobalVariableGet(GvKey("L1Ext"));
   if(GlobalVariableCheck(GvKey("L1Stop")))  g_l1StopLine  = GlobalVariableGet(GvKey("L1Stop"));
   if(GlobalVariableCheck(GvKey("L2Tk")))    g_l2Ticket    = (ulong)GlobalVariableGet(GvKey("L2Tk"));
   if(GlobalVariableCheck(GvKey("L2Pk")))    g_l2PeakClose = GlobalVariableGet(GvKey("L2Pk"));
   if(GlobalVariableCheck(GvKey("L2PkRdy"))) g_l2PeakReady = (GlobalVariableGet(GvKey("L2PkRdy")) > 0.5);
   if(GlobalVariableCheck(GvKey("L2Stop")))  g_l2StopLine  = GlobalVariableGet(GvKey("L2Stop"));
   if(GlobalVariableCheck(GvKey("L3Tk")))    g_l3Ticket    = (ulong)GlobalVariableGet(GvKey("L3Tk"));
   if(GlobalVariableCheck(GvKey("L3Pk")))    g_l3PeakClose = GlobalVariableGet(GvKey("L3Pk"));
   if(GlobalVariableCheck(GvKey("L3PkRdy"))) g_l3PeakReady = (GlobalVariableGet(GvKey("L3PkRdy")) > 0.5);
   if(GlobalVariableCheck(GvKey("L3Stop")))  g_l3StopLine  = GlobalVariableGet(GvKey("L3Stop"));
}

//+------------------------------------------------------------------+
//| DST-aware NY Trading Day & Offline Macro Guard                   |
//+------------------------------------------------------------------+
bool IsUsDstUtc(const datetime utcTs)
{
   MqlDateTime dt;
   TimeToStruct(utcTs, dt);
   if(dt.mon < 3 || dt.mon > 11) return false;
   if(dt.mon > 3 && dt.mon < 11) return true;
   int firstDow = (dt.day_of_week - ((dt.day - 1) % 7) + 7) % 7;
   int firstSun = 1 + ((7 - firstDow) % 7);
   if(dt.mon == 3)
   {
      int secondSun = firstSun + 7;
      if(dt.day > secondSun) return true;
      if(dt.day < secondSun) return false;
      return (dt.hour >= 7);
   }
   if(dt.day < firstSun) return true;
   if(dt.day > firstSun) return false;
   return (dt.hour < 6);
}

datetime ServerToNyTime(const datetime serverTs)
{
   datetime utcTs = (datetime)((long)serverTs - (long)InpBrokerUtcOffsetHours * 3600);
   int nyShift = IsUsDstUtc(utcTs) ? -4 : -5;
   return (datetime)((long)utcTs + (long)nyShift * 3600);
}

int XauTradingDayKey(const datetime serverBarTime)
{
   datetime shifted = (datetime)((long)ServerToNyTime(serverBarTime) + 7 * 3600);
   MqlDateTime dt;
   TimeToStruct(shifted, dt);
   return dt.year * 10000 + dt.mon * 100 + dt.day;
}

bool IsMacroEntryBlocked(const datetime serverBarTime, string &reasonOut)
{
   reasonOut = "绿灯常规";
   datetime nyTs = ServerToNyTime(serverBarTime);
   MqlDateTime ny;
   TimeToStruct(nyTs, ny);

   // 1. Monday reopen thin-liquidity first hour (Sun 18:00-19:00 NY)
   if(InpBlockMondayOpen && ny.day_of_week == 0 && ny.hour == 18)
   {
      reasonOut = "红灯·周一开盘首小时";
      return true;
   }

   // 2. First Friday NFP red window (NY 07:30-09:00)
   if(InpBlockNfpWindow && ny.day_of_week == 5 && ny.day >= 1 && ny.day <= 7)
   {
      int nyMin = ny.hour * 60 + ny.min;
      if(nyMin >= 450 && nyMin <= 540)
      {
         reasonOut = "红灯·非农NFP核弹窗";
         return true;
      }
   }
   return false;
}

//+------------------------------------------------------------------+
//| Broker specs, lot quantization & dynamic IAR sizing              |
//+------------------------------------------------------------------+
bool ResolveFillingMode(const string sym, ENUM_ORDER_TYPE_FILLING &modeOut)
{
   long filling = 0, exeRaw = 0;
   if(!SymbolInfoInteger(sym, SYMBOL_FILLING_MODE, filling) ||
      !SymbolInfoInteger(sym, SYMBOL_TRADE_EXEMODE, exeRaw))
      return false;
   ENUM_SYMBOL_TRADE_EXECUTION execMode = (ENUM_SYMBOL_TRADE_EXECUTION)exeRaw;
   if(execMode == SYMBOL_TRADE_EXECUTION_REQUEST || execMode == SYMBOL_TRADE_EXECUTION_INSTANT)
   { modeOut = ORDER_FILLING_FOK; return true; }
   if((filling & SYMBOL_FILLING_FOK) != 0) { modeOut = ORDER_FILLING_FOK; return true; }
   if((filling & SYMBOL_FILLING_IOC) != 0) { modeOut = ORDER_FILLING_IOC; return true; }
   if(execMode == SYMBOL_TRADE_EXECUTION_EXCHANGE) { modeOut = ORDER_FILLING_RETURN; return true; }
   return false;
}

double PriceValuePerLot()
{
   double tickSize = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double tickVal  = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double cSize    = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_CONTRACT_SIZE);
   if(tickSize > 0.0 && tickVal > 0.0) return tickVal / tickSize;
   return MathMax(1.0, cSize);
}

double QuantizePositiveLots(const double rawLots, const double capLots)
{
   double minLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double maxLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double step   = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(minLot <= 0.0) minLot = 0.04;
   if(step   <= 0.0) step   = 0.04;
   if(maxLot <= 0.0) maxLot = 100.0;

   double hi = MathMin(maxLot, capLots);
   if(hi + 1e-9 < minLot) return 0.0;
   double clamped = MathMax(minLot, MathMin(hi, rawLots));
   double steps = MathRound((clamped - minLot) / step);
   if(steps < 0.0) steps = 0.0;
   double res = minLot + steps * step;
   if(res > hi + 1e-9) res -= step;
   return NormalizeDouble(MathMax(minLot, MathMin(hi, res)), 2);
}

double CalcDynamicLegLots(const double atrVal, const double baseRiskPct, const double iarRank, const double remainingCap)
{
   double cap = MathMin(InpMaxLotsPerLeg, remainingCap);
   if(!InpUseDynamicSizing)
      return QuantizePositiveLots(InpFixedLotsPerLeg, cap);
   if(atrVal <= 1e-9) return 0.0;

   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   double perPrice = PriceValuePerLot();
   if(equity <= 0.0 || perPrice <= 1e-9) return 0.0;

   double effRiskPct = baseRiskPct * (1.5 - MathMax(0.0, MathMin(1.0, iarRank))) * MathMax(0.1, InpRiskScale);
   double riskMoney  = equity * (effRiskPct / 100.0);
   double idealLots  = riskMoney / (atrVal * perPrice);
   return QuantizePositiveLots(idealLots, cap);
}

//+------------------------------------------------------------------+
//| Causal Math Helpers: Wilder ATR, EMA, Midrank                    |
//+------------------------------------------------------------------+
bool BuildWilderAtr(const double &h[], const double &l[], const double &c[], const int n, const int period, double &out[])
{
   if(n <= period + 1) return false;
   ArrayResize(out, n);
   ArrayInitialize(out, 0.0);
   double sum = 0.0;
   for(int i = 1; i <= period; i++)
   {
      double tr = MathMax(h[i], c[i - 1]) - MathMin(l[i], c[i - 1]);
      sum += tr;
   }
   out[period] = sum / period;
   double alpha = 1.0 / (double)period;
   for(int i = period + 1; i < n; i++)
   {
      double tr = MathMax(h[i], c[i - 1]) - MathMin(l[i], c[i - 1]);
      out[i] = out[i - 1] * (1.0 - alpha) + tr * alpha;
   }
   return true;
}

bool BuildEmaSeries(const double &src[], const int n, const int period, double &out[])
{
   if(n <= period) return false;
   ArrayResize(out, n);
   ArrayInitialize(out, 0.0);
   double sum = 0.0;
   for(int i = 0; i < period; i++) sum += src[i];
   out[period - 1] = sum / period;
   double alpha = 2.0 / ((double)period + 1.0);
   for(int i = period; i < n; i++)
      out[i] = src[i] * alpha + out[i - 1] * (1.0 - alpha);
   return true;
}

double ComputeMidrank(const double &arr[], const int endIdx, const int winLen, const double curVal)
{
   int start = endIdx - winLen + 1;
   if(start < 0 || winLen <= 0) return 0.5;
   double score = 0.0;
   int valid = 0;
   for(int i = start; i <= endIdx; i++)
   {
      if(arr[i] <= 0.0) continue;
      valid++;
      if(arr[i] < curVal) score += 1.0;
      else if(MathAbs(arr[i] - curVal) <= 1e-12) score += 0.5;
   }
   if(valid <= 0) return 0.5;
   return score / (double)valid;
}

//+------------------------------------------------------------------+
//| Master Causal Evaluation of All 3 B-Team S4 Legs                 |
//+------------------------------------------------------------------+
bool ComputeAllIndicatorsAndSignals()
{
   // Fetch 900 closed H1 bars (~39 trading days -> always covers full current month opening week!)
   const int NEED = 900;
   MqlRates rates[];
   ArraySetAsSeries(rates, false);
   int copied = CopyRates(_Symbol, InpTimeframe, 1, NEED, rates);
   if(copied < 250) return false;

   double o[], h[], l[], c[];
   ArrayResize(o, copied); ArrayResize(h, copied);
   ArrayResize(l, copied); ArrayResize(c, copied);
   for(int i = 0; i < copied; i++)
   {
      o[i] = rates[i].open;
      h[i] = rates[i].high;
      l[i] = rates[i].low;
      c[i] = rates[i].close;
   }

   double atr14[], ema13[], ema30[], ema100[];
   if(!BuildWilderAtr(h, l, c, copied, 14, atr14)) return false;
   if(!BuildEmaSeries(c, copied, 13,  ema13))      return false;
   if(!BuildEmaSeries(c, copied, 30,  ema30))      return false;
   if(!BuildEmaSeries(c, copied, 100, ema100))     return false;

   int last = copied - 1;
   g_atr14 = atr14[last];
   if(g_atr14 <= 1e-12) return false;

   g_iarRank1h = ComputeMidrank(atr14, last - 1, 100, g_atr14);
   g_ema30     = ema30[last];
   g_ema100    = ema100[last];

   // --- LEG 1: SMC Liquidity Sweep (1:1 builtin_smc_sweep default: lb=15, ema30/100, sl=2.0 ATR, trail=5.5 ATR) ---
   double prevHi15 = h[last - 1];
   double prevLo15 = l[last - 1];
   for(int k = last - 15; k <= last - 1; k++)
   {
      if(h[k] > prevHi15) prevHi15 = h[k];
      if(l[k] < prevLo15) prevLo15 = l[k];
   }
   int bias = 0;
   if(g_ema30 > g_ema100 && c[last] > g_ema100) bias = 1;
   else if(g_ema30 < g_ema100 && c[last] < g_ema100) bias = -1;
   g_smcBias = (double)bias;

   int sig1 = 0;
   g_smcInitSlHint = 0.0;
   if(bias == 1 && l[last] < prevLo15 && c[last] > prevLo15 && c[last] > o[last])
   {
      sig1 = 1;
      g_smcInitSlHint = l[last] - 2.0 * g_atr14;
   }
   else if(bias == -1 && h[last] > prevHi15 && c[last] < prevHi15 && c[last] < o[last])
   {
      sig1 = -1;
      g_smcInitSlHint = h[last] + 2.0 * g_atr14;
   }
   g_legSignal[0] = sig1;

   // --- LEG 2: Three Soldiers + Elder Range Power (1:1 builtin_soldiers_elder_power) ---
   double powerSum = 0.0;
   for(int k = last - 9; k <= last; k++)
   {
      if(atr14[k] > 1e-12)
         powerSum += (h[k] + l[k] - 2.0 * ema13[k]) / atr14[k];
   }
   g_elderNetPower = powerSum / 10.0;

   double priorHi20 = h[last - 1];
   double priorLo20 = l[last - 1];
   for(int k = last - 20; k <= last - 1; k++)
   {
      if(h[k] > priorHi20) priorHi20 = h[k];
      if(l[k] < priorLo20) priorLo20 = l[k];
   }

   bool bullBodies = (c[last] > o[last] && (c[last] - o[last]) >= 0.35 * atr14[last]) &&
                     (c[last - 1] > o[last - 1] && (c[last - 1] - o[last - 1]) >= 0.35 * atr14[last - 1]) &&
                     (c[last - 2] > o[last - 2] && (c[last - 2] - o[last - 2]) >= 0.35 * atr14[last - 2]);
   bool bearBodies = (c[last] < o[last] && (o[last] - c[last]) >= 0.35 * atr14[last]) &&
                     (c[last - 1] < o[last - 1] && (o[last - 1] - c[last - 1]) >= 0.35 * atr14[last - 1]) &&
                     (c[last - 2] < o[last - 2] && (o[last - 2] - c[last - 2]) >= 0.35 * atr14[last - 2]);

   int sig2 = 0;
   if(g_elderNetPower > 0.25 && c[last] > priorHi20 && c[last] > c[last - 1] && c[last - 1] > c[last - 2] && bullBodies)
      sig2 = 1;
   else if(g_elderNetPower < -0.25 && c[last] < priorLo20 && c[last] < c[last - 1] && c[last - 1] < c[last - 2] && bearBodies)
      sig2 = -1;
   g_legSignal[1] = sig2;

   // --- LEG 3: Monthly Opening-Week IB (1:1 builtin_monthly_open_week_ib: first 5 completed XAU trading days of month) ---
   int curDayKey = -1;
   bool dayStartedAtBoundary = false;
   double dayHi = 0.0, dayLo = 0.0;

   int curMonthKey = -1;
   bool fullMonth = false;
   int owCount = 0;
   double owHi = 0.0, owLo = 0.0;
   bool mLevelsReady = false;

   for(int i = 0; i < copied; i++)
   {
      int dKey = XauTradingDayKey(rates[i].time);
      int mKey = dKey / 100; // YYYYMM

      bool sealedDay = false;
      double sealedHi = 0.0, sealedLo = 0.0;

      if(dKey == curDayKey)
      {
         if(h[i] > dayHi) dayHi = h[i];
         if(l[i] < dayLo) dayLo = l[i];
      }
      else
      {
         if(curDayKey >= 0 && dayStartedAtBoundary)
         {
            sealedDay = true;
            sealedHi = dayHi;
            sealedLo = dayLo;
         }
         dayStartedAtBoundary = (curDayKey >= 0);
         curDayKey = dKey;
         dayHi = h[i];
         dayLo = l[i];
      }

      if(mKey != curMonthKey)
      {
         fullMonth = (curMonthKey >= 0);
         curMonthKey = mKey;
         owCount = 0;
         owHi = 0.0; owLo = 0.0;
         mLevelsReady = false;
      }
      else if(fullMonth && sealedDay && owCount < 5)
      {
         if(owCount == 0) { owHi = sealedHi; owLo = sealedLo; }
         else
         {
            if(sealedHi > owHi) owHi = sealedHi;
            if(sealedLo < owLo) owLo = sealedLo;
         }
         owCount++;
         if(owCount == 5) mLevelsReady = true;
      }
   }

   g_mIbReady = mLevelsReady;
   g_mIbHigh  = mLevelsReady ? owHi : 0.0;
   g_mIbLow   = mLevelsReady ? owLo : 0.0;

   int sig3 = 0;
   if(g_mIbReady)
   {
      if(c[last - 1] <= g_mIbHigh && c[last] > g_mIbHigh) sig3 = 1;
      else if(c[last - 1] >= g_mIbLow && c[last] < g_mIbLow) sig3 = -1;
   }
   g_legSignal[2] = sig3;

   g_indReady = true;
   return true;
}

//+------------------------------------------------------------------+
//| Hedging Per-Magic Real Position Queries & Execution              |
//| STRICTLY IGNORES MANUAL ORDERS (Magic == 0) AND OTHER EAs!       |
//+------------------------------------------------------------------+
bool GetLegRealPosition(const int idx, ulong &ticketOut, int &sideOut, double &volOut, double &entryOut, double &slOut, double &pnlOut)
{
   ticketOut = 0; sideOut = 0; volOut = 0.0; entryOut = 0.0; slOut = 0.0; pnlOut = 0.0;
   ulong targetMagic = LegMagic(idx);
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || !PositionSelectByTicket(tk)) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if((ulong)PositionGetInteger(POSITION_MAGIC) != targetMagic) continue;

      long ptype = PositionGetInteger(POSITION_TYPE);
      ticketOut = tk;
      sideOut   = (ptype == POSITION_TYPE_BUY) ? 1 : -1;
      volOut    = PositionGetDouble(POSITION_VOLUME);
      entryOut  = PositionGetDouble(POSITION_PRICE_OPEN);
      slOut     = PositionGetDouble(POSITION_SL);
      pnlOut    = PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
      return true;
   }
   return false;
}

double TotalEaGrossLots()
{
   double total = 0.0;
   for(int i = 0; i < 3; i++)
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      if(GetLegRealPosition(i, tk, side, vol, entry, sl, pnl))
         total += vol;
   }
   return NormalizeDouble(total, 2);
}

double ComputeCatastropheSlPrice(const int side, const double refPx, const double lots)
{
   if(g_atr14 <= 1e-12 || lots <= 0.0) return 0.0;
   double perPrice = PriceValuePerLot();
   double dist = 0.0;
   if(InpCatastropheSlAtr > 0.0) dist = InpCatastropheSlAtr * g_atr14;
   if(InpMaxLossUsdPerLeg > 0.0 && perPrice > 1e-9)
   {
      double usdDist = InpMaxLossUsdPerLeg / (lots * perPrice);
      dist = (dist > 0.0) ? MathMin(dist, usdDist) : usdDist;
   }
   if(dist <= 0.0) return 0.0;

   double pt = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   int digits = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   double stopLvl = (double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * pt;
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);

   double sl = (side > 0) ? (refPx - dist) : (refPx + dist);
   if(side > 0) sl = MathMin(sl, bid - stopLvl - 5.0 * pt);
   else         sl = MathMax(sl, ask + stopLvl + 5.0 * pt);
   return NormalizeDouble(sl, digits);
}

bool CloseLegPosition(const int idx, const string reason)
{
   ulong targetMagic = LegMagic(idx);
   bool allOk = true;
   int closedCnt = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || !PositionSelectByTicket(tk)) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if((ulong)PositionGetInteger(POSITION_MAGIC) != targetMagic) continue;

      g_trade.SetExpertMagicNumber(targetMagic);
      if(g_trade.PositionClose(tk, (ulong)InpSlippagePoints))
      {
         closedCnt++;
         PrintFormat("[AuLab HedgeS4] 腿%d 平仓成功 #%I64u (Magic=%I64u) 原因=%s", idx + 1, tk, targetMagic, reason);
      }
      else
      {
         allOk = false;
         PrintFormat("[AuLab HedgeS4] 腿%d 平仓失败 #%I64u ret=%u", idx + 1, tk, g_trade.ResultRetcode());
      }
   }
   return (closedCnt > 0 && allOk);
}

bool OpenLegPosition(const int idx, const int side, const double lots)
{
   if(side == 0 || lots <= 0.0) return false;
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   if(InpMaxSpreadPoints > 0 && spread > InpMaxSpreadPoints)
   {
      PrintFormat("[AuLab HedgeS4] 腿%d 点差过高 %d > %d，跳过本次开仓", idx + 1, (int)spread, InpMaxSpreadPoints);
      return false;
   }

   double refPx = (side > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double slPx  = ComputeCatastropheSlPrice(side, refPx, lots);

   ulong magic = LegMagic(idx);
   g_trade.SetExpertMagicNumber(magic);
   string cmt = LegComment(idx);
   bool ok = (side > 0)
             ? g_trade.Buy(lots, _Symbol, 0.0, slPx, 0.0, cmt)
             : g_trade.Sell(lots, _Symbol, 0.0, slPx, 0.0, cmt);
   if(ok)
      PrintFormat("[AuLab HedgeS4] 腿%d 开%s %.2f手 Magic=%I64u 灾害SL=%.2f",
                  idx + 1, side > 0 ? "多" : "空", lots, magic, slPx);
   else
      PrintFormat("[AuLab HedgeS4] 腿%d 开仓失败 side=%d lots=%.2f ret=%u",
                  idx + 1, side, lots, g_trade.ResultRetcode());
   return ok;
}

void EnsureLegCatastropheSl(const int idx)
{
   if(InpCatastropheSlAtr <= 0.0 && InpMaxLossUsdPerLeg <= 0.0) return;
   ulong tk; int side; double vol, entry, curSl, pnl;
   if(!GetLegRealPosition(idx, tk, side, vol, entry, curSl, pnl)) return;
   if(curSl > 0.0) return;

   double slPx = ComputeCatastropheSlPrice(side, entry, vol);
   if(slPx <= 0.0) return;
   if(!PositionSelectByTicket(tk)) return;
   double tp = PositionGetDouble(POSITION_TP);
   g_trade.SetExpertMagicNumber(LegMagic(idx));
   if(g_trade.PositionModify(tk, slPx, tp))
      PrintFormat("[AuLab HedgeS4] 腿%d 补挂服务端灾害硬止损 #%I64u SL=%.2f", idx + 1, tk, slPx);
}

//+------------------------------------------------------------------+
//| Dark Chinese Hedging HUD & Chart Lines                           |
//+------------------------------------------------------------------+
string FormatCountdown(const datetime barOpen)
{
   int secPerBar = PeriodSeconds(InpTimeframe);
   if(barOpen <= 0 || secPerBar <= 0) return "--:--";
   long rem = (long)barOpen + (long)secPerBar - (long)TimeCurrent();
   if(rem < 0) rem = 0;
   return StringFormat("%02d:%02d", (int)(rem / 60), (int)(rem % 60));
}

void UpsertHudBg(const string name, const int x, const int y, const int w, const int h)
{
   if(ObjectFind(0, name) < 0)
   {
      ObjectCreate(0, name, OBJ_RECTANGLE_LABEL, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_BGCOLOR, C'14,18,28');
      ObjectSetInteger(0, name, OBJPROP_BORDER_COLOR, C'68,84,116');
      ObjectSetInteger(0, name, OBJPROP_BORDER_TYPE, BORDER_FLAT);
      ObjectSetInteger(0, name, OBJPROP_BACK, false);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   }
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_XSIZE, w);
   ObjectSetInteger(0, name, OBJPROP_YSIZE, h);
}

void UpsertHudLabel(const string name, const int x, const int y, const string text, const color clr, const int sz = 9, const bool bold = false)
{
   if(ObjectFind(0, name) < 0)
   {
      ObjectCreate(0, name, OBJ_LABEL, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetString(0, name, OBJPROP_FONT, bold ? "Microsoft YaHei Bold" : "Microsoft YaHei");
      ObjectSetInteger(0, name, OBJPROP_BACK, false);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   }
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, sz);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetString(0, name, OBJPROP_TEXT, text);
}

void UpsertHLine(const string name, const double price, const color clr, const ENUM_LINE_STYLE style, const string label)
{
   if(!InpShowChartLines || price <= 0.0)
   {
      if(ObjectFind(0, name) >= 0) ObjectDelete(0, name);
      return;
   }
   if(ObjectFind(0, name) < 0)
   {
      ObjectCreate(0, name, OBJ_HLINE, 0, 0, price);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   }
   ObjectSetDouble(0, name, OBJPROP_PRICE, price);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetInteger(0, name, OBJPROP_STYLE, style);
   ObjectSetString(0, name, OBJPROP_TEXT, label);
}

void RenderDashboard()
{
   if(MQLInfoInteger(MQL_TESTER) != 0 && MQLInfoInteger(MQL_VISUAL_MODE) == 0) return;
   string pfx = HudPrefix();
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);

   ulong tk[3]; int side[3]; double vol[3], entry[3], sl[3], pnl[3];
   bool hasPos[3];
   double totalSignedLots = 0.0, totalGrossLots = 0.0, totalPnl = 0.0;
   for(int i = 0; i < 3; i++)
   {
      hasPos[i] = GetLegRealPosition(i, tk[i], side[i], vol[i], entry[i], sl[i], pnl[i]);
      if(hasPos[i])
      {
         totalSignedLots += (double)side[i] * vol[i];
         totalGrossLots  += vol[i];
         totalPnl        += pnl[i];
      }
   }

   UpsertHLine(pfx + "Line_L1",   hasPos[0] ? g_l1StopLine : 0.0, clrDodgerBlue, STYLE_DASH, "腿1 SMC 5.5ATR离场线");
   UpsertHLine(pfx + "Line_L2",   hasPos[1] ? g_l2StopLine : 0.0, clrViolet,     STYLE_DASH, "腿2 三兵 5L/3S吊灯线");
   UpsertHLine(pfx + "Line_L3",   hasPos[2] ? g_l3StopLine : 0.0, clrGold,       STYLE_DASH, "腿3 月度IB 5ATR吊灯线");
   UpsertHLine(pfx + "Line_MIbH", g_mIbReady ? g_mIbHigh   : 0.0, clrSteelBlue,  STYLE_DOT,  "月度首周IB上沿");
   UpsertHLine(pfx + "Line_MIbL", g_mIbReady ? g_mIbLow    : 0.0, clrSteelBlue,  STYLE_DOT,  "月度首周IB下沿");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx + "Hud_");
      Comment(StringFormat("AuLab HedgeS4 | EA总仓:%.2f(净%+.2f) | 浮盈:%+.1f | %s | %s",
                           totalGrossLots, totalSignedLots, totalPnl, g_macroStatusTxt, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Hud_Bg", 14, 24, 650, 248);
   string modeTag = InpUseDynamicSizing
      ? StringFormat("动态IAR×%.2f · 单腿%.2f/总%.2f", InpRiskScale, InpMaxLotsPerLeg, InpMaxTotalLots)
      : StringFormat("固定%.2f/腿 · 总上限%.2f", InpFixedLotsPerLeg, InpMaxTotalLots);
   UpsertHudLabel(pfx + "Hud_T", 26, 32,
                  StringFormat("AuLab 3合1动态锁仓 B组S4 (Hedging隔离) | %s·%s | %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  clrGold, 9, true);

   color sumClr = (totalPnl > 0.0) ? clrLimeGreen : ((totalPnl < 0.0) ? clrTomato : clrSilver);
   UpsertHudLabel(pfx + "Hud_Sum", 26, 58,
                  StringFormat("EA持仓(不含手工单): 总 %.2f手 (净 %+.2f手)  |  EA浮盈: %+.2f USD",
                               totalGrossLots, totalSignedLots, totalPnl),
                  sumClr, 9, true);

   bool en[3];
   en[0] = InpEnableLeg1_SmcSweep;
   en[1] = InpEnableLeg2_Soldiers;
   en[2] = InpEnableLeg3_MonthlyIb;
   string names[3];
   names[0] = "腿1 SMC扫荡";
   names[1] = "腿2 三兵Elder";
   names[2] = "腿3 月度首周";
   double exits[3];
   exits[0] = g_l1StopLine;
   exits[1] = g_l2StopLine;
   exits[2] = g_l3StopLine;

   for(int i = 0; i < 3; i++)
   {
      string rowTxt;
      color rowClr = clrLightSteelBlue;
      if(!en[i])
         rowTxt = StringFormat("%s (#%I64u): 已停用", names[i], LegMagic(i));
      else if(!hasPos[i])
         rowTxt = StringFormat("%s (#%I64u): 空仓待机", names[i], LegMagic(i));
      else
      {
         rowTxt = StringFormat("%s (#%I64u): %s %.2f手 @%.1f | 离场:%.1f | 灾SL:%.1f | %+.1f$",
                               names[i], LegMagic(i), side[i] > 0 ? "多" : "空",
                               vol[i], entry[i], exits[i], sl[i], pnl[i]);
         rowClr = (side[i] > 0) ? clrMediumSeaGreen : clrTomato;
      }
      UpsertHudLabel(pfx + StringFormat("Hud_L%d", i + 1), 26, 86 + i * 24, rowTxt, rowClr, 9);
   }

   string biasTxt = (g_smcBias > 0.0) ? "多" : ((g_smcBias < 0.0) ? "空" : "中性");
   string mIbTxt  = g_mIbReady ? StringFormat("%.0f~%.0f", g_mIbLow, g_mIbHigh) : "首周构筑中";
   UpsertHudLabel(pfx + "Hud_Ind", 26, 162,
                  StringFormat("ATR14:%.1f(IAR%.0f%%) | SMC偏向:%s | Elder:%.2f | 月度IB:%s",
                               g_atr14, g_iarRank1h * 100.0, biasTxt, g_elderNetPower, mIbTxt),
                  clrDeepSkyBlue, 9);

   bool isRed = (StringFind(g_macroStatusTxt, "红灯") >= 0);
   UpsertHudLabel(pfx + "Hud_Mac", 26, 188,
                  StringFormat("离线守卫: %s  |  点差:%d/%d  |  K线倒计时:%s",
                               g_macroStatusTxt, (int)spread, InpMaxSpreadPoints, cd),
                  isRed ? clrOrangeRed : clrMediumSeaGreen, 9, isRed);

   UpsertHudLabel(pfx + "Hud_Foot", 26, 214,
                  StringFormat("单腿灾备SL: %.1fATR / $%.0f  |  净值:$%.0f  |  绝不触碰手工单(Magic=0)",
                               InpCatastropheSlAtr, InpMaxLossUsdPerLeg, AccountInfoDouble(ACCOUNT_EQUITY)),
                  clrDarkGray, 8);
   ChartRedraw(0);
}

//+------------------------------------------------------------------+
//| Lifecycle & Bar Close Engine                                     |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;

   if(InpMagicNumber == 0)
   {
      Alert("[AuLab HedgeS4] 锁仓版 EA 禁止设 InpMagicNumber=0！请设为非零基数(如 202670)以隔离手工单。");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpMaxLotsPerLeg <= 0.0 || InpMaxTotalLots < InpMaxLotsPerLeg)
   {
      Alert("[AuLab HedgeS4] InpMaxTotalLots 必须 >= InpMaxLotsPerLeg！");
      return INIT_PARAMETERS_INCORRECT;
   }

   long marginMode = AccountInfoInteger(ACCOUNT_MARGIN_MODE);
   if(marginMode != ACCOUNT_MARGIN_MODE_RETAIL_HEDGING)
   {
      Alert("[AuLab HedgeS4] 检测到当前账户不是锁仓(Hedging)模式！请在锁仓账户挂载本 EA。");
      return INIT_FAILED;
   }

   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   LoadAuxState();
   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0)
   {
      ComputeAllIndicatorsAndSignals();
      IsMacroEntryBlocked(TimeCurrent(), g_macroStatusTxt);
   }

   for(int i = 0; i < 3; i++) EnsureLegCatastropheSl(i);

   g_initialized = true;
   SaveAuxState();
   RenderDashboard();
   PrintFormat("[AuLab HedgeS4 v2.10] Ready %s %s | Magics=%I64u/%I64u/%I64u | Dyn=%s Scale=%.2f MaxLeg=%.2f MaxTot=%.2f",
               _Symbol, EnumToString(InpTimeframe), LegMagic(0), LegMagic(1), LegMagic(2),
               InpUseDynamicSizing ? "ON" : "OFF", InpRiskScale, InpMaxLotsPerLeg, InpMaxTotalLots);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   if(g_initialized && reason != REASON_INITFAILED) SaveAuxState();
   ObjectsDeleteAll(0, HudPrefix());
   Comment("");
}

void OnTick()
{
   if(!g_initialized) return;

   datetime barTime = iTime(_Symbol, InpTimeframe, 1);
   if(barTime <= 0 || barTime == g_lastBarTime)
   {
      datetime nowTs = TimeCurrent();
      if(nowTs != g_lastHudTs)
      {
         g_lastHudTs = nowTs;
         IsMacroEntryBlocked(nowTs, g_macroStatusTxt);
         RenderDashboard();
      }
      return;
   }

   if(!ComputeAllIndicatorsAndSignals()) return;
   g_lastBarTime = barTime;

   double closePx = iClose(_Symbol, InpTimeframe, 1);
   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
   if(closePx <= 0.0 || g_atr14 <= 1e-12) return;

   bool macroBlocked = IsMacroEntryBlocked(TimeCurrent(), g_macroStatusTxt);

   // 1. Evaluate independent EXITS on each leg's real MT5 ticket (NEVER blocked by macro guard!)
   // Leg 0: SMC Liquidity Sweep (initial 2.0 ATR structure stop + 5.5 ATR high/low Chandelier close check)
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      if(GetLegRealPosition(0, tk, side, vol, entry, sl, pnl))
      {
         if(tk != g_l1Ticket)
         {
            g_l1Ticket  = tk;
            g_l1Extreme = (side > 0) ? MathMax(entry, highPx) : MathMin(entry, lowPx);
            if(g_l1InitSl <= 0.0)
               g_l1InitSl = (side > 0) ? (entry - 2.0 * g_atr14) : (entry + 2.0 * g_atr14);
         }
         else
         {
            g_l1Extreme = (side > 0) ? MathMax(g_l1Extreme, highPx) : MathMin(g_l1Extreme, lowPx);
         }
         double trail = (side > 0) ? (g_l1Extreme - 5.5 * g_atr14) : (g_l1Extreme + 5.5 * g_atr14);
         g_l1StopLine = (side > 0) ? MathMax(g_l1InitSl, trail) : MathMin(g_l1InitSl, trail);

         bool hit = (side > 0) ? (closePx <= g_l1StopLine) : (closePx >= g_l1StopLine);
         if(!InpEnableLeg1_SmcSweep)
            CloseLegPosition(0, "leg_disabled");
         else if(hit)
            CloseLegPosition(0, "smc_chandelier_exit");
         else
            EnsureLegCatastropheSl(0);
      }
      else
      {
         g_l1Ticket = 0; g_l1InitSl = 0.0; g_l1Extreme = 0.0; g_l1StopLine = 0.0;
      }
   }

   // Leg 1: Three Soldiers + Elder Power (Asymmetric 5.0L / 3.0S close-based Chandelier + opposite reversal)
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      if(GetLegRealPosition(1, tk, side, vol, entry, sl, pnl))
      {
         if(tk != g_l2Ticket) { g_l2Ticket = tk; g_l2PeakClose = closePx; g_l2PeakReady = true; }
         else if(!g_l2PeakReady) { g_l2PeakClose = closePx; g_l2PeakReady = true; }
         else g_l2PeakClose = (side > 0) ? MathMax(g_l2PeakClose, closePx) : MathMin(g_l2PeakClose, closePx);

         double mult = (side > 0) ? 5.0 : 3.0;
         double w = mult * g_atr14;
         g_l2StopLine = (side > 0) ? (g_l2PeakClose - w) : (g_l2PeakClose + w);

         if(!InpEnableLeg2_Soldiers)
            CloseLegPosition(1, "leg_disabled");
         else if((double)side * (g_l2PeakClose - closePx) >= w)
            CloseLegPosition(1, "soldiers_chandelier_exit");
         else if(g_legSignal[1] == -side)
            CloseLegPosition(1, "soldiers_reverse_signal");
         else
            EnsureLegCatastropheSl(1);
      }
      else
      {
         g_l2Ticket = 0; g_l2PeakClose = 0.0; g_l2PeakReady = false; g_l2StopLine = 0.0;
      }
   }

   // Leg 2: Monthly Opening-Week IB (Symmetric 5.0 ATR close-based Chandelier + opposite reversal)
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      if(GetLegRealPosition(2, tk, side, vol, entry, sl, pnl))
      {
         if(tk != g_l3Ticket) { g_l3Ticket = tk; g_l3PeakClose = closePx; g_l3PeakReady = true; }
         else if(!g_l3PeakReady) { g_l3PeakClose = closePx; g_l3PeakReady = true; }
         else g_l3PeakClose = (side > 0) ? MathMax(g_l3PeakClose, closePx) : MathMin(g_l3PeakClose, closePx);

         double w = 5.0 * g_atr14;
         g_l3StopLine = (side > 0) ? (g_l3PeakClose - w) : (g_l3PeakClose + w);

         if(!InpEnableLeg3_MonthlyIb)
            CloseLegPosition(2, "leg_disabled");
         else if((double)side * (g_l3PeakClose - closePx) >= w)
            CloseLegPosition(2, "monthly_ib_chandelier_exit");
         else if(g_legSignal[2] == -side)
            CloseLegPosition(2, "monthly_ib_reverse_signal");
         else
            EnsureLegCatastropheSl(2);
      }
      else
      {
         g_l3Ticket = 0; g_l3PeakClose = 0.0; g_l3PeakReady = false; g_l3StopLine = 0.0;
      }
   }

   // 2. Evaluate independent NEW ENTRIES per leg (only when that leg is flat & macro guard is GREEN)
   if(!macroBlocked)
   {
      // Leg 0: SMC Liquidity Sweep
      {
         ulong tk; int side; double vol, entry, sl, pnl;
         bool hasPos = GetLegRealPosition(0, tk, side, vol, entry, sl, pnl);
         if(InpEnableLeg1_SmcSweep && !hasPos && g_legSignal[0] != 0)
         {
            double rem = MathMax(0.0, InpMaxTotalLots - TotalEaGrossLots());
            double lots0 = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, rem);
            if(lots0 > 0.0 && OpenLegPosition(0, g_legSignal[0], lots0))
            {
               g_l1InitSl   = g_smcInitSlHint;
               g_l1Extreme  = (g_legSignal[0] > 0) ? highPx : lowPx;
               g_l1StopLine = g_smcInitSlHint;
            }
         }
      }

      // Leg 1: Three Soldiers + Elder Power
      {
         ulong tk; int side; double vol, entry, sl, pnl;
         bool hasPos = GetLegRealPosition(1, tk, side, vol, entry, sl, pnl);
         if(InpEnableLeg2_Soldiers && !hasPos && g_legSignal[1] != 0)
         {
            double rem = MathMax(0.0, InpMaxTotalLots - TotalEaGrossLots());
            double lots1 = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, rem);
            if(lots1 > 0.0 && OpenLegPosition(1, g_legSignal[1], lots1))
            {
               g_l2PeakReady = false;
               double m = (g_legSignal[1] > 0) ? 5.0 : 3.0;
               g_l2StopLine  = closePx - (double)g_legSignal[1] * m * g_atr14;
            }
         }
      }

      // Leg 2: Monthly Opening-Week IB
      {
         ulong tk; int side; double vol, entry, sl, pnl;
         bool hasPos = GetLegRealPosition(2, tk, side, vol, entry, sl, pnl);
         if(InpEnableLeg3_MonthlyIb && !hasPos && g_legSignal[2] != 0)
         {
            double rem = MathMax(0.0, InpMaxTotalLots - TotalEaGrossLots());
            double lots2 = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, rem);
            if(lots2 > 0.0 && OpenLegPosition(2, g_legSignal[2], lots2))
            {
               g_l3PeakReady = false;
               g_l3StopLine  = closePx - (double)g_legSignal[2] * 5.0 * g_atr14;
            }
         }
      }
   }

   SaveAuxState();
   RenderDashboard();
}
//+------------------------------------------------------------------+
