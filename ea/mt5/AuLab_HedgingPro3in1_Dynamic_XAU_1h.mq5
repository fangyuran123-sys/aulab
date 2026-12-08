//+------------------------------------------------------------------+
//|                         AuLab_HedgingPro3in1_Dynamic_XAU_1h.mq5  |
//|  AuLab 3合1动态锁仓主控EA (Hedging原生版 · 零手工单干扰)          |
//|  Leg 1 (Base+1): 首2小时 IB × CLV 线性信念 + 1h SuperTrend(4.5)  |
//|  Leg 2 (Base+2): 8H 波动率升水 × Qstick(6) + 8H SuperTrend(2.5)  |
//|  Leg 3 (Base+3): 1h ATR 升水 × TR 漂移 + 5.0 ATR 收盘吊灯        |
//|  三腿独立Magic持仓 · 动态IAR 0.04步长 · 单腿灾备硬损 · 离线非农防线|
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "2.10"
#property description "AuLab 3合1动态锁仓EA (Hedging原生版 · 三腿独立Magic绝不碰手工单 · 首2hIB + 8H升水Qstick + 1h升水TR · 0.04步长动态IAR)"

#include <Trade/Trade.mqh>

//--- 1. 动态仓位与三腿设置 (默认适配 $10,000 / 100x / 0.04步长 锁仓账户)
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 宿主图表周期 (固定 H1)
input bool            InpUseDynamicSizing      = true;         // true=动态IAR风险定仓(按券商步长自动扩缩); false=固定手数
input double          InpRiskScale             = 1.00;         // 动态风险倍率 (1.00=稳健0.25%/腿; 1.40=进取0.35%/腿)
input double          InpFixedLotsPerLeg       = 0.04;         // 单腿固定手数 (仅关闭动态定仓时生效)
input double          InpMaxLotsPerLeg         = 0.12;         // 单腿最大手数上限 ($10k建议0.12; $100k可调至1.00)
input double          InpMaxTotalLots          = 0.24;         // 三腿累计总持仓上限 (防三腿叠加过重; $10k稳健0.24 / $100k可调2.00)
input bool            InpEnableLeg1_First2hIb  = true;         // 启用腿1 (Base+1): 首2小时 IB × CLV SuperTrend(4.5)
input bool            InpEnableLeg2_Mtf8hCont  = true;         // 启用腿2 (Base+2): +0h 8H 波动率升水 × Qstick SuperTrend(2.5)
input bool            InpEnableLeg3_ContangoTr = true;         // 启用腿3 (Base+3): 1h ATR 升水 × TR 漂移吊灯(5.0)

//--- 2. 单腿服务端灾害硬止损 & 离线宏观守卫 (零外部网络依赖)
input double          InpCatastropheSlAtr      = 8.0;          // 每腿独立服务端灾害硬止损 (ATR14倍数, 0=关闭; 平时由收盘线平仓)
input double          InpMaxLossUsdPerLeg      = 600.0;        // 单腿服务端绝对兜底上限 (USD, 0=不限; 与ATR硬损取更紧者)
input bool            InpBlockNfpWindow        = true;         // 每月首周五非农前后禁开新仓 (美东 07:30-09:00，不影响持仓平仓)
input bool            InpBlockMondayOpen       = true;         // 周一开盘首小时薄流动性禁开新仓 (美东周日 18:00-19:00)
input int             InpBrokerUtcOffsetHours  = 2;            // 券商服务器相对 UTC 偏移 (冬令时+2 / 夏令时+3 / 纯UTC填0)

//--- 3. 锁仓 Magic 隔离与可视化 (手工单 Magic=0，EA 绝对不触碰手工单！)
input ulong           InpMagicNumber           = 202660;       // 锁仓主Magic基数 (三腿隔离为 Base+1 / Base+2 / Base+3，禁止填0)
input int             InpMaxSpreadPoints       = 80;           // 开仓最大允许点差 (Points, 0=不限; 平仓永不受限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示左上角暗色中文锁仓总控 HUD
input bool            InpShowChartLines        = true;         // 图表绘制三腿各自离场参考线

//--- Global runtime state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
bool                    g_indReady       = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastHudTs      = 0;
string                  g_macroStatusTxt = "绿灯常规";

//--- Latest shared H1 + 8H indicator snapshot
double                  g_atr14          = 0.0;
double                  g_iarRank1h      = 0.5;
double                  g_st1hLine       = 0.0;
int                     g_st1hDir        = 0;
int                     g_st1hFlip       = 0;
double                  g_ibHigh         = 0.0;
double                  g_ibLow          = 0.0;
bool                    g_ibReady        = false;
double                  g_clv6           = 0.0;
double                  g_convScale      = 1.0;

double                  g_atr14_8h       = 0.0;
double                  g_iarRank8h      = 0.5;
double                  g_contango8h     = 1.0;
int                     g_st8hDir        = 0;
int                     g_st8hFlip       = 0;
double                  g_st8hLine       = 0.0;
bool                    g_sealed8hNow    = false;
long                    g_last8hBucketId = 0;

double                  g_contango1h     = 1.0;
double                  g_trDrift10      = 0.0;
double                  g_sma48          = 0.0;

//--- Per-leg signals & lightweight persisted tracking (actual positions read directly from MT5!)
int                     g_legSignal[3]   = {0, 0, 0};
int                     g_lastEntryDay[3]= {0, 0, 0};
ulong                   g_l3PeakTicket   = 0;
double                  g_l3PeakClose    = 0.0;
bool                    g_l3PeakReady    = false;
double                  g_l3ChandStop    = 0.0;

//+------------------------------------------------------------------+
//| Magic routing & state persistence                                |
//+------------------------------------------------------------------+
ulong LegMagic(const int idx)
{
   return InpMagicNumber + (ulong)(idx + 1);
}

string LegComment(const int idx)
{
   if(idx == 0) return StringFormat("AuLab_Hedge_L1_IB_%I64u", LegMagic(0));
   if(idx == 1) return StringFormat("AuLab_Hedge_L2_8H_%I64u", LegMagic(1));
   return StringFormat("AuLab_Hedge_L3_TR_%I64u", LegMagic(2));
}

string GvKey(const string suffix)
{
   string env = (MQLInfoInteger(MQL_TESTER) != 0) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_HedgePro3_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

string HudPrefix()
{
   return StringFormat("AuLabHdgPro3_%I64u_", InpMagicNumber);
}

void SaveAuxState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("Last8hB"),  (double)g_last8hBucketId);
   GlobalVariableSet(GvKey("L3Tk"),     (double)g_l3PeakTicket);
   GlobalVariableSet(GvKey("L3Pk"),     g_l3PeakClose);
   GlobalVariableSet(GvKey("L3PkRdy"),  g_l3PeakReady ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("L3Stop"),   g_l3ChandStop);
   for(int i = 0; i < 3; i++)
      GlobalVariableSet(GvKey(StringFormat("L%d_Day", i)), (double)g_lastEntryDay[i]);
}

void LoadAuxState()
{
   if(GlobalVariableCheck(GvKey("Last8hB"))) g_last8hBucketId = (long)GlobalVariableGet(GvKey("Last8hB"));
   if(GlobalVariableCheck(GvKey("L3Tk")))    g_l3PeakTicket   = (ulong)GlobalVariableGet(GvKey("L3Tk"));
   if(GlobalVariableCheck(GvKey("L3Pk")))    g_l3PeakClose    = GlobalVariableGet(GvKey("L3Pk"));
   if(GlobalVariableCheck(GvKey("L3PkRdy"))) g_l3PeakReady    = (GlobalVariableGet(GvKey("L3PkRdy")) > 0.5);
   if(GlobalVariableCheck(GvKey("L3Stop")))  g_l3ChandStop    = GlobalVariableGet(GvKey("L3Stop"));
   for(int i = 0; i < 3; i++)
   {
      string k = GvKey(StringFormat("L%d_Day", i));
      if(GlobalVariableCheck(k)) g_lastEntryDay[i] = (int)GlobalVariableGet(k);
   }
}

//+------------------------------------------------------------------+
//| DST-aware NY Trading Day, 8H Bucket Clock & Offline Macro Guard  |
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

long Xau8hBucketId(const datetime serverBarTime)
{
   datetime shifted = (datetime)((long)ServerToNyTime(serverBarTime) + 7 * 3600);
   MqlDateTime dt;
   TimeToStruct(shifted, dt);
   long dayKey = (long)dt.year * (long)10000 + (long)dt.mon * (long)100 + (long)dt.day;
   long bIdx   = (long)(dt.hour / 8);
   return dayKey * (long)10 + bIdx;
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

double CalcDynamicLegLots(const double atrVal, const double baseRiskPct, const double iarRank, const double convMult, const double remainingCap)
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
   double idealLots  = (riskMoney / (atrVal * perPrice)) * MathMax(0.25, MathMin(1.0, convMult));
   return QuantizePositiveLots(idealLots, cap);
}

//+------------------------------------------------------------------+
//| Causal Math Helpers: Wilder ATR, Midrank, SuperTrend             |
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

void RunSuperTrendSeries(const double &h[], const double &l[], const double &c[], const double &atr[],
                         const int n, const int startIdx, const double mult,
                         int &dirOut, int &flipOut, double &lineOut)
{
   dirOut = 0; flipOut = 0; lineOut = 0.0;
   if(n <= startIdx + 2) return;

   int dir = -1;
   double upper = (h[startIdx] + l[startIdx]) * 0.5 + mult * atr[startIdx];
   double lower = (h[startIdx] + l[startIdx]) * 0.5 - mult * atr[startIdx];

   for(int i = startIdx + 1; i < n; i++)
   {
      double mid = (h[i] + l[i]) * 0.5;
      double bUp = mid + mult * atr[i];
      double bLo = mid - mult * atr[i];
      upper = (c[i - 1] <= upper) ? MathMin(bUp, upper) : bUp;
      lower = (c[i - 1] >= lower) ? MathMax(bLo, lower) : bLo;
      int prevDir = dir;
      if(dir < 0 && c[i] > upper) dir = 1;
      else if(dir > 0 && c[i] < lower) dir = -1;
      if(i == n - 1)
      {
         dirOut  = dir;
         flipOut = (dir != prevDir) ? dir : 0;
         lineOut = (dir > 0) ? lower : upper;
      }
   }
}

//+------------------------------------------------------------------+
//| Master Causal Evaluation of All 3 Orthogonal Legs                |
//+------------------------------------------------------------------+
bool ComputeAllIndicatorsAndSignals()
{
   const int NEED = 750;
   MqlRates rates[];
   ArraySetAsSeries(rates, false);
   int copied = CopyRates(_Symbol, InpTimeframe, 1, NEED, rates);
   if(copied < 400) return false;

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

   double atr14[], atr5[], atr20[];
   if(!BuildWilderAtr(h, l, c, copied, 14, atr14)) return false;
   if(!BuildWilderAtr(h, l, c, copied, 5,  atr5))  return false;
   if(!BuildWilderAtr(h, l, c, copied, 20, atr20)) return false;

   int last = copied - 1;
   g_atr14 = atr14[last];
   if(g_atr14 <= 1e-12 || atr20[last] <= 1e-12) return false;

   g_iarRank1h = ComputeMidrank(atr14, last - 1, 100, g_atr14);

   // --- LEG 1: First-2h IB x CLV(6) + Wide SuperTrend(14, 4.5) ---
   RunSuperTrendSeries(h, l, c, atr14, copied, 15, 4.5, g_st1hDir, g_st1hFlip, g_st1hLine);

   int curDay = XauTradingDayKey(rates[last].time);
   bool sawPriorDay = false;
   for(int i = last; i >= 0; i--)
   {
      if(XauTradingDayKey(rates[i].time) != curDay) { sawPriorDay = true; break; }
   }
   int dayStartIdx = last;
   while(dayStartIdx > 0 && XauTradingDayKey(rates[dayStartIdx - 1].time) == curDay)
      dayStartIdx--;
   int ibCount = last - dayStartIdx + 1;
   g_ibReady = (sawPriorDay && ibCount >= 2);
   if(g_ibReady)
   {
      g_ibHigh = MathMax(h[dayStartIdx], h[dayStartIdx + 1]);
      g_ibLow  = MathMin(l[dayStartIdx], l[dayStartIdx + 1]);
   }
   else
   {
      g_ibHigh = 0.0; g_ibLow = 0.0;
   }

   double clvSum = 0.0;
   for(int k = last - 5; k <= last; k++)
   {
      if(h[k] > l[k]) clvSum += (2.0 * c[k] - h[k] - l[k]) / (h[k] - l[k]);
   }
   g_clv6 = clvSum / 6.0;
   g_convScale = MathMin(1.0, MathMax(0.50, MathAbs(g_clv6) / 0.50));

   int sig1 = 0;
   if(g_ibReady && ibCount > 2)
   {
      if(c[last - 1] <= g_ibHigh && c[last] > g_ibHigh && g_clv6 > 0.0) sig1 = 1;
      else if(c[last - 1] >= g_ibLow && c[last] < g_ibLow && g_clv6 < 0.0) sig1 = -1;
   }
   g_legSignal[0] = sig1;

   // --- LEG 2: +0h Sealed 8H Contango x Qstick(6) + 8H SuperTrend(10, 2.5) ---
   double mo[], mh[], ml[], mc[];
   long mbId[];
   int mCount = 0;
   ArrayResize(mo, 150); ArrayResize(mh, 150); ArrayResize(ml, 150); ArrayResize(mc, 150); ArrayResize(mbId, 150);

   long curB = -1;
   double bo = 0, bh = 0, bl = 0, bc = 0;
   bool firstPartialSkipped = false;
   for(int i = 0; i < copied; i++)
   {
      long bid = Xau8hBucketId(rates[i].time);
      if(bid != curB)
      {
         if(curB >= 0)
         {
            if(firstPartialSkipped && mCount < 150)
            {
               mo[mCount] = bo; mh[mCount] = bh; ml[mCount] = bl; mc[mCount] = bc; mbId[mCount] = curB;
               mCount++;
            }
            firstPartialSkipped = true;
         }
         curB = bid;
         bo = o[i]; bh = h[i]; bl = l[i]; bc = c[i];
      }
      else
      {
         bh = MathMax(bh, h[i]);
         bl = MathMin(bl, l[i]);
         bc = c[i];
      }
   }
   datetime liveBarTime = iTime(_Symbol, InpTimeframe, 0);
   long liveBucket = (liveBarTime > 0) ? Xau8hBucketId(liveBarTime) : Xau8hBucketId((datetime)((long)rates[last].time + 3600));
   bool sealedNow = (curB >= 0 && firstPartialSkipped && liveBucket != curB);
   if(sealedNow && mCount < 150)
   {
      mo[mCount] = bo; mh[mCount] = bh; ml[mCount] = bl; mc[mCount] = bc; mbId[mCount] = curB;
      mCount++;
   }

   g_sealed8hNow = false;
   g_legSignal[1] = 0;
   g_st8hFlip = 0;
   if(mCount >= 55)
   {
      double matr14[], matr5[], matr20[], matr10[];
      if(BuildWilderAtr(mh, ml, mc, mCount, 14, matr14) &&
         BuildWilderAtr(mh, ml, mc, mCount, 5,  matr5) &&
         BuildWilderAtr(mh, ml, mc, mCount, 20, matr20) &&
         BuildWilderAtr(mh, ml, mc, mCount, 10, matr10))
      {
         int mlst = mCount - 1;
         g_atr14_8h   = matr14[mlst];
         g_iarRank8h  = ComputeMidrank(matr14, mlst - 1, 30, g_atr14_8h);
         g_contango8h = (matr20[mlst] > 1e-12) ? (matr5[mlst] / matr20[mlst]) : 1.0;

         int stDir8 = 0, stFlip8 = 0; double stLine8 = 0.0;
         RunSuperTrendSeries(mh, ml, mc, matr10, mCount, 11, 2.5, stDir8, stFlip8, stLine8);
         g_st8hDir  = stDir8;
         g_st8hLine = stLine8;

         long latestSealedId = mbId[mlst];
         if(latestSealedId > g_last8hBucketId)
         {
            g_sealed8hNow = true;
            g_st8hFlip = stFlip8;

            int side8 = (mc[mlst] > mh[mlst - 1]) ? 1 : ((mc[mlst] < ml[mlst - 1]) ? -1 : 0);
            if(side8 != 0 && g_contango8h < 0.85)
            {
               double sma24 = 0.0;
               for(int k = mlst - 23; k <= mlst; k++) sma24 += mc[k];
               sma24 /= 24.0;
               double qsum6 = 0.0;
               for(int k = mlst - 5; k <= mlst; k++) qsum6 += (mc[k] - mo[k]);
               if((double)side8 * (mc[mlst] - sma24) > 0.0 && (double)side8 * qsum6 > 0.0)
                  g_legSignal[1] = side8;
            }
            g_last8hBucketId = latestSealedId;
         }
      }
   }

   // --- LEG 3: 1h ATR Contango x TR Drift Chandelier (5.0 ATR) ---
   double sma48Sum = 0.0;
   for(int k = last - 47; k <= last; k++) sma48Sum += c[k];
   g_sma48 = sma48Sum / 48.0;
   g_contango1h = atr5[last] / atr20[last];

   double trSum10 = 0.0, bodySum10 = 0.0;
   for(int k = last - 9; k <= last; k++)
   {
      trSum10   += MathMax(h[k], c[k - 1]) - MathMin(l[k], c[k - 1]);
      bodySum10 += (c[k] - o[k]);
   }
   g_trDrift10 = (trSum10 > 1e-12) ? (bodySum10 / trSum10) : 0.0;

   int sig3 = 0;
   int pb3 = (c[last] > h[last - 1]) ? 1 : ((c[last] < l[last - 1]) ? -1 : 0);
   if(pb3 != 0 && g_contango1h < 0.85 && (double)pb3 * (c[last] - g_sma48) > 0.0 && (double)pb3 * g_trDrift10 >= 0.35)
      sig3 = pb3;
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
         PrintFormat("[AuLab HedgePro3] 腿%d 平仓成功 #%I64u (Magic=%I64u) 原因=%s", idx + 1, tk, targetMagic, reason);
      }
      else
      {
         allOk = false;
         PrintFormat("[AuLab HedgePro3] 腿%d 平仓失败 #%I64u ret=%u", idx + 1, tk, g_trade.ResultRetcode());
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
      PrintFormat("[AuLab HedgePro3] 腿%d 点差过高 %d > %d，跳过本次开仓", idx + 1, (int)spread, InpMaxSpreadPoints);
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
      PrintFormat("[AuLab HedgePro3] 腿%d 开%s %.2f手 Magic=%I64u 灾害SL=%.2f",
                  idx + 1, side > 0 ? "多" : "空", lots, magic, slPx);
   else
      PrintFormat("[AuLab HedgePro3] 腿%d 开仓失败 side=%d lots=%.2f ret=%u",
                  idx + 1, side, lots, g_trade.ResultRetcode());
   return ok;
}

void EnsureLegCatastropheSl(const int idx)
{
   if(InpCatastropheSlAtr <= 0.0 && InpMaxLossUsdPerLeg <= 0.0) return;
   ulong tk; int side; double vol, entry, curSl, pnl;
   if(!GetLegRealPosition(idx, tk, side, vol, entry, curSl, pnl)) return;
   if(curSl > 0.0) return; // already protected at entry

   double slPx = ComputeCatastropheSlPrice(side, entry, vol);
   if(slPx <= 0.0) return;
   if(!PositionSelectByTicket(tk)) return;
   double tp = PositionGetDouble(POSITION_TP);
   g_trade.SetExpertMagicNumber(LegMagic(idx));
   if(g_trade.PositionModify(tk, slPx, tp))
      PrintFormat("[AuLab HedgePro3] 腿%d 补挂服务端灾害硬止损 #%I64u SL=%.2f", idx + 1, tk, slPx);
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

   // Chart reference lines (only drawn when that leg holds an active ticket)
   UpsertHLine(pfx + "Line_ST1h", hasPos[0] ? g_st1hLine   : 0.0, clrDodgerBlue, STYLE_DOT,  "腿1 ST(4.5)离场线");
   UpsertHLine(pfx + "Line_ST8h", hasPos[1] ? g_st8hLine   : 0.0, clrViolet,     STYLE_DOT,  "腿2 8H-ST(2.5)离场线");
   UpsertHLine(pfx + "Line_Ch3",  hasPos[2] ? g_l3ChandStop : 0.0, clrGold,      STYLE_DASH, "腿3 5ATR吊灯线");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx + "Hud_");
      Comment(StringFormat("AuLab HedgePro3 | EA总仓:%.2f(净%+.2f) | 浮盈:%+.1f | %s | %s",
                           totalGrossLots, totalSignedLots, totalPnl, g_macroStatusTxt, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Hud_Bg", 14, 24, 650, 248);
   string modeTag = InpUseDynamicSizing
      ? StringFormat("动态IAR×%.2f · 单腿%.2f/总%.2f", InpRiskScale, InpMaxLotsPerLeg, InpMaxTotalLots)
      : StringFormat("固定%.2f/腿 · 总上限%.2f", InpFixedLotsPerLeg, InpMaxTotalLots);
   UpsertHudLabel(pfx + "Hud_T", 26, 32,
                  StringFormat("AuLab 3合1动态锁仓EA (Hedging隔离) | %s·%s | %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  clrGold, 9, true);

   color sumClr = (totalPnl > 0.0) ? clrLimeGreen : ((totalPnl < 0.0) ? clrTomato : clrSilver);
   UpsertHudLabel(pfx + "Hud_Sum", 26, 58,
                  StringFormat("EA持仓(不含手工单): 总 %.2f手 (净 %+.2f手)  |  EA浮盈: %+.2f USD",
                               totalGrossLots, totalSignedLots, totalPnl),
                  sumClr, 9, true);

   bool en[3];
   en[0] = InpEnableLeg1_First2hIb;
   en[1] = InpEnableLeg2_Mtf8hCont;
   en[2] = InpEnableLeg3_ContangoTr;
   string names[3];
   names[0] = "腿1 首2hIB";
   names[1] = "腿2 8H升水";
   names[2] = "腿3 1h升水";
   double exits[3];
   exits[0] = g_st1hLine;
   exits[1] = g_st8hLine;
   exits[2] = g_l3ChandStop;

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

   UpsertHudLabel(pfx + "Hud_Ind", 26, 162,
                  StringFormat("1h ATR:%.1f(IAR%.0f%%) CLV:%.2f | 8H升水:%.2f | 1h升水:%.2f TR漂移:%.2f",
                               g_atr14, g_iarRank1h * 100.0, g_clv6, g_contango8h, g_contango1h, g_trDrift10),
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
      Alert("[AuLab HedgePro3] 锁仓版 EA 禁止设 InpMagicNumber=0！请设为非零基数(如 202660)以隔离手工单。");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpMaxLotsPerLeg <= 0.0 || InpMaxTotalLots < InpMaxLotsPerLeg)
   {
      Alert("[AuLab HedgePro3] InpMaxTotalLots 必须 >= InpMaxLotsPerLeg！");
      return INIT_PARAMETERS_INCORRECT;
   }

   long marginMode = AccountInfoInteger(ACCOUNT_MARGIN_MODE);
   if(marginMode != ACCOUNT_MARGIN_MODE_RETAIL_HEDGING)
   {
      Alert("[AuLab HedgePro3] 检测到当前账户不是锁仓(Hedging)模式！净持仓账户请使用 AuLab_NettingPro3in1_Dynamic_XAU_1h.mq5。");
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

   // Ensure any existing EA tickets have catastrophe SL attached
   for(int i = 0; i < 3; i++) EnsureLegCatastropheSl(i);

   g_initialized = true;
   SaveAuxState();
   RenderDashboard();
   PrintFormat("[AuLab HedgePro3 v2.10] Ready %s %s | Magics=%I64u/%I64u/%I64u | Dyn=%s Scale=%.2f MaxLeg=%.2f MaxTot=%.2f",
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
   if(closePx <= 0.0 || g_atr14 <= 1e-12) return;

   int dayKey = XauTradingDayKey(barTime);
   bool macroBlocked = IsMacroEntryBlocked(TimeCurrent(), g_macroStatusTxt);

   // 1. Evaluate independent EXITS on each leg's real MT5 ticket (NEVER blocked by macro guard!)
   // Leg 0 (First-2h IB): Wide 1h SuperTrend(14, 4.5) flip exit
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      if(GetLegRealPosition(0, tk, side, vol, entry, sl, pnl))
      {
         if(!InpEnableLeg1_First2hIb)
            CloseLegPosition(0, "leg_disabled");
         else if(g_st1hFlip == -side)
            CloseLegPosition(0, "supertrend_1h_flip");
         else
            EnsureLegCatastropheSl(0);
      }
   }

   // Leg 1 (+0h 8H Contango Qstick): 8H SuperTrend(10, 2.5) flip exit on 8H seal
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      if(GetLegRealPosition(1, tk, side, vol, entry, sl, pnl))
      {
         if(!InpEnableLeg2_Mtf8hCont)
            CloseLegPosition(1, "leg_disabled");
         else if(g_sealed8hNow && g_st8hFlip == -side)
            CloseLegPosition(1, "supertrend_8h_flip");
         else
            EnsureLegCatastropheSl(1);
      }
   }

   // Leg 2 (1h Contango TR Drift): Pure 5.0 ATR close-based Chandelier exit (keyed by real ticket!)
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      if(GetLegRealPosition(2, tk, side, vol, entry, sl, pnl))
      {
         if(tk != g_l3PeakTicket)
         {
            g_l3PeakTicket = tk;
            g_l3PeakClose  = closePx;
            g_l3PeakReady  = true;
         }
         else if(!g_l3PeakReady)
         {
            g_l3PeakClose = closePx;
            g_l3PeakReady = true;
         }
         else
         {
            g_l3PeakClose = (side > 0) ? MathMax(g_l3PeakClose, closePx) : MathMin(g_l3PeakClose, closePx);
         }
         double w = 5.0 * g_atr14;
         g_l3ChandStop = (side > 0) ? (g_l3PeakClose - w) : (g_l3PeakClose + w);

         if(!InpEnableLeg3_ContangoTr)
            CloseLegPosition(2, "leg_disabled");
         else if((double)side * (g_l3PeakClose - closePx) >= w)
            CloseLegPosition(2, "chandelier_5atr_exit");
         else
            EnsureLegCatastropheSl(2);
      }
      else
      {
         g_l3PeakTicket = 0;
         g_l3PeakClose  = 0.0;
         g_l3PeakReady  = false;
         g_l3ChandStop  = 0.0;
      }
   }

   // 2. Evaluate independent NEW ENTRIES per leg (only when that leg is flat & macro guard is GREEN)
   if(!macroBlocked)
   {
      // Leg 0: First-2h IB x CLV
      {
         ulong tk; int side; double vol, entry, sl, pnl;
         bool hasPos = GetLegRealPosition(0, tk, side, vol, entry, sl, pnl);
         if(InpEnableLeg1_First2hIb && !hasPos && g_legSignal[0] != 0 && g_lastEntryDay[0] != dayKey)
         {
            double rem = MathMax(0.0, InpMaxTotalLots - TotalEaGrossLots());
            double lots0 = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, g_convScale, rem);
            if(lots0 > 0.0 && OpenLegPosition(0, g_legSignal[0], lots0))
               g_lastEntryDay[0] = dayKey;
         }
      }

      // Leg 1: +0h 8H Contango x Qstick (only on 8H seal)
      {
         ulong tk; int side; double vol, entry, sl, pnl;
         bool hasPos = GetLegRealPosition(1, tk, side, vol, entry, sl, pnl);
         if(InpEnableLeg2_Mtf8hCont && g_sealed8hNow && !hasPos && g_legSignal[1] != 0 && g_lastEntryDay[1] != dayKey)
         {
            double rem = MathMax(0.0, InpMaxTotalLots - TotalEaGrossLots());
            double lots1 = CalcDynamicLegLots(g_atr14_8h, 0.50, g_iarRank8h, 1.0, rem);
            if(lots1 > 0.0 && OpenLegPosition(1, g_legSignal[1], lots1))
               g_lastEntryDay[1] = dayKey;
         }
      }

      // Leg 2: 1h Contango x TR Drift
      {
         ulong tk; int side; double vol, entry, sl, pnl;
         bool hasPos = GetLegRealPosition(2, tk, side, vol, entry, sl, pnl);
         if(InpEnableLeg3_ContangoTr && !hasPos && g_legSignal[2] != 0 && g_lastEntryDay[2] != dayKey)
         {
            double rem = MathMax(0.0, InpMaxTotalLots - TotalEaGrossLots());
            double lots2 = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, 1.0, rem);
            if(lots2 > 0.0 && OpenLegPosition(2, g_legSignal[2], lots2))
            {
               g_lastEntryDay[2] = dayKey;
               g_l3PeakReady = false;
               g_l3ChandStop = closePx - (double)g_legSignal[2] * 5.0 * g_atr14;
            }
         }
      }
   }

   SaveAuxState();
   RenderDashboard();
}
//+------------------------------------------------------------------+
