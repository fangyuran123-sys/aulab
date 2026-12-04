//+------------------------------------------------------------------+
//|                                                  小科比7合1.mq5   |
//|   1:1 port of AuLab builtin_kobe_7in1 (机器人 v4.1 + 红蓝止损线)   |
//|   四合1: BB(21,1.0)+ATR(5) | 四合2: RF(20,3.5)                    |
//|   四合3: Range Filter [DW](14,2.618,Cond_EMA=2)                  |
//|   红/蓝「损xxxx」止损: 信号K线选最远趋势线，从 sig-1 回溯触线影线极值 |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "2.00"
#property description "小科比7合1 · 红蓝止损版 (机器人v4.1三线共振 + 100%原版红蓝损xxxx止损线 + 暗色HUD看板 + Magic隔离)"

#include <Trade/Trade.mqh>

//--- 基础下单与周期
input double          InpLots                  = 0.04;         // 固定下单手数
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1; 也可切 M30/M15)

//--- 四合1: BB(21, 1.0) 轨外突破 + ATR(5) 阶梯跟踪
input int             InpBbPeriod              = 21;           // 四合1 布林周期
input double          InpBbMult                = 1.0;          // 四合1 布林标准差倍数
input int             InpAtr1Period            = 5;            // 四合1 Wilder ATR 周期
input double          InpAtr1Mult              = 1.0;          // 四合1 ATR 倍数

//--- 四合2: Range Filter (20, 3.5)
input int             InpRf2Period             = 20;           // 四合2 RangeFilter 周期
input double          InpRf2Mult               = 3.5;          // 四合2 RangeFilter 倍数

//--- 四合3: DonovanWall Range Filter [DW] (14, 2.618, Cond_EMA=2)
input int             InpRf3Period             = 14;           // 四合3 DW-RF 周期
input double          InpRf3Mult               = 2.618;        // 四合3 DW-RF 黄金比例倍数
input int             InpRf3AvSamples          = 2;            // 四合3 Cond_EMA 平滑样本数

//--- 原版红/蓝「损xxxx」止损线 (100% 精确公式)
input bool            InpUseRedBlueStop        = true;         // 开启原版红/蓝「损xxxx」止损线 (推荐开启)
input int             InpRbLookbackMax         = 500;          // 红蓝止损最大回溯K线数 (从信号前1根起查)
input bool            InpRbIntradayStop        = true;         // true=盘中触线立即止损(与服务端SL一致); false=仅收盘破线平仓
input bool            InpShowStopLine          = true;         // 在图表绘制蓝/红「损xxxx」水平止损线

//--- 可选过滤与附加风控 (默认关闭 = 纯原版三线共振 + 红蓝止损)
input int             InpEmaFilterPeriod       = 0;            // 科比1 EMA过滤周期 (0=关闭; 60=开启EMA60顺势)
input bool            InpExitOnLine1Flip       = false;        // 四合1翻向先平仓 (false=等三线反手或红蓝止损)
input int             InpRiskAtrPeriod         = 14;           // 风控 Wilder ATR 周期
input double          InpStopAtr               = 0.0;          // 附加固定硬止损 ATR 倍数 (0=禁用)
input double          InpTrailAtr              = 0.0;          // 附加吊灯追踪 ATR 倍数 (0=禁用)

//--- 实盘执行、账户隔离与图表看板
input ulong           InpMagicNumber           = 202610;       // EA Magic号 (0=Netting管理全仓; >0按Magic锁仓隔离)
input bool            InpBrokerHardStop        = true;         // true=同步红蓝/ATR止损至券商服务端SL; false=仅EA本地触发
input int             InpMaxSpreadPoints       = 80;           // 最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示图表左上角暗色中文状态看板 (HUD)

//--- Global state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastCommentTs  = 0;
datetime                g_entryExactTime = 0;
datetime                g_entryBarTime   = 0;
ulong                   g_posIdent       = 0;
int                     g_lastPosSign    = 0;
double                  g_entryPx        = 0.0;
double                  g_peakHigh       = 0.0;
double                  g_troughLow      = 0.0;
bool                    g_pendingExit    = false;

//--- Active Red/Blue stop-loss state
double                  g_rbStopPx       = 0.0;
int                     g_rbAnchor       = 0;            // 1=四合1, 2=四合2, 3=四合3
int                     g_rbLookback     = 0;            // 触线K线距信号K线的回溯根数
int                     g_rbStopDir      = 0;            // 1=蓝线多头止损, -1=红线空头止损

//--- Incremental indicator state (1:1 Kobe7In1Indicator)
bool                    g_indReady       = false;
bool                    g_indInited      = false;
datetime                g_indLastBar     = 0;
double                  g_atr1           = 0.0;
double                  g_atrRisk        = 0.0;
double                  g_s1             = 0.0;
int                     g_d1             = 0;
double                  g_avrng2         = 0.0;
double                  g_smrng2         = 0.0;
double                  g_s2             = 0.0;
int                     g_d2             = 0;
double                  g_avrng3         = 0.0;
double                  g_smrng3         = 0.0;
double                  g_raw3           = 0.0;
double                  g_s3             = 0.0;
int                     g_d3             = 0;
double                  g_emaFilter      = 0.0;
bool                    g_emaInited      = false;
bool                    g_prevAllLong    = false;
bool                    g_prevAllShort   = false;
bool                    g_robotLong      = false;
bool                    g_robotShort     = false;

//--- Circular history buffer for exact Red/Blue stop-loss lookback
int                     g_histCap        = 0;
int                     g_histHead       = 0;
int                     g_histCount      = 0;
double                  g_histS1[];
double                  g_histS2[];
double                  g_histS3[];
double                  g_histHigh[];
double                  g_histLow[];

//+------------------------------------------------------------------+
//| Circular history helpers (O(1) push, 0 = latest closed bar [1])  |
//+------------------------------------------------------------------+
void ResetHistoryBuffer(const int cap)
{
   g_histCap   = MathMax(64, cap);
   g_histHead  = 0;
   g_histCount = 0;
   ArrayResize(g_histS1,   g_histCap);
   ArrayResize(g_histS2,   g_histCap);
   ArrayResize(g_histS3,   g_histCap);
   ArrayResize(g_histHigh, g_histCap);
   ArrayResize(g_histLow,  g_histCap);
}

void PushHistory(const double s1, const double s2, const double s3, const double h, const double lo)
{
   if(g_histCap <= 0) ResetHistoryBuffer(MathMax(600, InpRbLookbackMax + 20));
   int slot = 0;
   if(g_histCount < g_histCap)
   {
      slot = (g_histHead + g_histCount) % g_histCap;
      g_histCount++;
   }
   else
   {
      slot = g_histHead;
      g_histHead = (g_histHead + 1) % g_histCap;
   }
   g_histS1[slot]   = s1;
   g_histS2[slot]   = s2;
   g_histS3[slot]   = s3;
   g_histHigh[slot] = h;
   g_histLow[slot]  = lo;
}

int HistSlot(const int offsetBack)
{
   return (g_histHead + g_histCount - 1 - offsetBack) % g_histCap;
}

//+------------------------------------------------------------------+
//| 100% Exact Red/Blue「损xxxx」Stop-Loss Formula                    |
//|  - Long (蓝损): pick lowest of (s1,s2,s3) at signal bar sig;      |
//|    walk backward strictly from sig-1 for first low[j] <= L[j].    |
//|  - Short(红损): pick highest of (s1,s2,s3) at signal bar sig;     |
//|    walk backward strictly from sig-1 for first high[j] >= L[j].   |
//+------------------------------------------------------------------+
bool CalcRedBlueStop(const int dir, double &stopOut, int &anchorOut, int &lookbackOut)
{
   stopOut = 0.0; anchorOut = 0; lookbackOut = 0;
   if(g_histCount < 2 || dir == 0) return false;

   int sigSlot = HistSlot(0);
   double v1 = g_histS1[sigSlot];
   double v2 = g_histS2[sigSlot];
   double v3 = g_histS3[sigSlot];

   if(dir > 0)
   {
      anchorOut = 1;
      double best = v1;
      if(v2 < best) { best = v2; anchorOut = 2; }
      if(v3 < best) { best = v3; anchorOut = 3; }
   }
   else
   {
      anchorOut = 1;
      double best = v1;
      if(v2 > best) { best = v2; anchorOut = 2; }
      if(v3 > best) { best = v3; anchorOut = 3; }
   }

   int maxBack = MathMin(g_histCount - 1, MathMax(1, InpRbLookbackMax));
   for(int offset = 1; offset <= maxBack; offset++)
   {
      int idx = HistSlot(offset);
      double lv = (anchorOut == 1) ? g_histS1[idx] : ((anchorOut == 2) ? g_histS2[idx] : g_histS3[idx]);
      if(dir > 0)
      {
         if(g_histLow[idx] <= lv)
         {
            stopOut     = g_histLow[idx];
            lookbackOut = offset;
            return true;
         }
      }
      else
      {
         if(g_histHigh[idx] >= lv)
         {
            stopOut     = g_histHigh[idx];
            lookbackOut = offset;
            return true;
         }
      }
   }
   return false;
}

//+------------------------------------------------------------------+
//| State persistence (isolated Live vs Strategy Tester & Magic)     |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_Kobe7in1_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

void ClearRbStopState()
{
   g_rbStopPx   = 0.0;
   g_rbAnchor   = 0;
   g_rbLookback = 0;
   g_rbStopDir  = 0;
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("PosIdent"),   (double)g_posIdent);
   GlobalVariableSet(GvKey("LastSign"),   (double)g_lastPosSign);
   GlobalVariableSet(GvKey("EntryPx"),    g_entryPx);
   GlobalVariableSet(GvKey("PeakHigh"),   g_peakHigh);
   GlobalVariableSet(GvKey("TroughLow"),  g_troughLow);
   GlobalVariableSet(GvKey("PendingEx"),  g_pendingExit ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("RbStopPx"),   g_rbStopPx);
   GlobalVariableSet(GvKey("RbAnchor"),   (double)g_rbAnchor);
   GlobalVariableSet(GvKey("RbLookback"), (double)g_rbLookback);
   GlobalVariableSet(GvKey("RbStopDir"),  (double)g_rbStopDir);
}

//+------------------------------------------------------------------+
//| Symbol / Lot / Filling checks                                    |
//+------------------------------------------------------------------+
bool ValidateFixedLots(const double rawLots)
{
   double minLot = 0, maxLot = 0, stepLot = 0;
   if(!SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN, minLot) ||
      !SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX, maxLot) ||
      !SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP, stepLot))
      return false;
   if(minLot <= 0 || maxLot <= 0 || stepLot <= 0) return false;
   if(rawLots + 1e-9 < minLot || rawLots - 1e-9 > maxLot) return false;
   double steps = MathRound((rawLots - minLot) / stepLot);
   return (MathAbs((minLot + steps * stepLot) - rawLots) <= 1e-6);
}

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

//+------------------------------------------------------------------+
//| Exact Kobe7In1 step (四合1 + 四合2 + 四合3 + 机器人v4.1)          |
//+------------------------------------------------------------------+
void ComputeBbAt(const double &closes[], const int endIdx, const int period, double &midOut, double &stdOut)
{
   double sum = 0.0;
   for(int k = endIdx - period + 1; k <= endIdx; k++)
      sum += closes[k];
   midOut = sum / (double)period;

   double vsum = 0.0;
   for(int k = endIdx - period + 1; k <= endIdx; k++)
   {
      double d = closes[k] - midOut;
      vsum += d * d;
   }
   // Population standard deviation (ddof=0), matching TradingView ta.stdev & Backtrader BollingerBands
   stdOut = MathSqrt(vsum / (double)period);
}

void StepKobeBar(const double c, const double prevC, const double h, const double lo,
                 const double bbMid, const double bbStd, const double atr1Raw)
{
   double bbTop    = bbMid + InpBbMult * bbStd;
   double bbBot    = bbMid - InpBbMult * bbStd;
   double atr1Val  = MathMax(1e-9, atr1Raw) * InpAtr1Mult;
   double absDiff  = MathAbs(c - prevC);

   double rf2A1    = 2.0 / ((double)InpRf2Period + 1.0);
   double rf2A2    = 2.0 / ((double)InpRf2Period * 2.0);
   double rf3A1    = 2.0 / ((double)InpRf3Period + 1.0);
   double rf3A2    = 2.0 / ((double)InpRf3Period * 2.0);
   double rf3AvA   = 2.0 / ((double)MathMax(1, InpRf3AvSamples) + 1.0);

   if(!g_indInited)
   {
      g_d1       = (c >= bbMid) ? 1 : -1;
      g_s1       = (g_d1 > 0) ? (lo - atr1Val) : (h + atr1Val);
      g_avrng2   = absDiff;
      g_smrng2   = absDiff;
      g_s2       = c;
      g_d2       = 0;
      g_avrng3   = absDiff;
      g_smrng3   = absDiff;
      g_raw3     = c;
      g_s3       = c;
      g_d3       = 0;
      g_indInited = true;
   }
   else
   {
      // 1. 四合1: BB(21, 1.0) 轨外突破 + ATR(5) 阶梯跟踪 (轨内走平)
      double prevS1 = g_s1;
      if(c > bbTop)
         g_s1 = MathMax(prevS1, lo - atr1Val);
      else if(c < bbBot)
         g_s1 = MathMin(prevS1, h + atr1Val);

      if(g_s1 > prevS1 + 1e-12)      g_d1 = 1;
      else if(g_s1 < prevS1 - 1e-12) g_d1 = -1;

      // 2. 四合2: 开源 Range Filter (20, 3.5)
      g_avrng2 = rf2A1 * absDiff + (1.0 - rf2A1) * g_avrng2;
      g_smrng2 = rf2A2 * g_avrng2 + (1.0 - rf2A2) * g_smrng2;
      double rf2Rng = g_smrng2 * InpRf2Mult;

      double prevS2 = g_s2;
      if(c > prevS2)
         g_s2 = ((c - rf2Rng) < prevS2) ? prevS2 : (c - rf2Rng);
      else
         g_s2 = ((c + rf2Rng) > prevS2) ? prevS2 : (c + rf2Rng);

      if(g_s2 > prevS2 + 1e-12)      g_d2 = 1;
      else if(g_s2 < prevS2 - 1e-12) g_d2 = -1;

      // 3. 四合3: DonovanWall Range Filter [DW] (14, 2.618, Cond_EMA av_samples=2)
      g_avrng3 = rf3A1 * absDiff + (1.0 - rf3A1) * g_avrng3;
      g_smrng3 = rf3A2 * g_avrng3 + (1.0 - rf3A2) * g_smrng3;
      double rf3Rng = g_smrng3 * InpRf3Mult;

      double prevRaw3 = g_raw3;
      if(c > prevRaw3)
         g_raw3 = ((c - rf3Rng) < prevRaw3) ? prevRaw3 : (c - rf3Rng);
      else
         g_raw3 = ((c + rf3Rng) > prevRaw3) ? prevRaw3 : (c + rf3Rng);

      double prevS3 = g_s3;
      if(MathAbs(g_raw3 - prevRaw3) > 1e-12)
         g_s3 = rf3AvA * g_raw3 + (1.0 - rf3AvA) * prevS3;

      if(g_s3 > prevS3 + 1e-12)      g_d3 = 1;
      else if(g_s3 < prevS3 - 1e-12) g_d3 = -1;
   }

   // Optional 科比1 EMA filter
   if(InpEmaFilterPeriod > 0)
   {
      double ea = 2.0 / ((double)InpEmaFilterPeriod + 1.0);
      if(!g_emaInited) { g_emaFilter = c; g_emaInited = true; }
      else             { g_emaFilter = ea * c + (1.0 - ea) * g_emaFilter; }
   }

   // 4. 机器人 v4.1 多/空: 三线方向首次同时转多或转空
   bool allLong  = (g_d1 == 1  && g_d2 == 1  && g_d3 == 1);
   bool allShort = (g_d1 == -1 && g_d2 == -1 && g_d3 == -1);
   g_robotLong   = (allLong  && !g_prevAllLong);
   g_robotShort  = (allShort && !g_prevAllShort);
   g_prevAllLong  = allLong;
   g_prevAllShort = allShort;

   // Record into circular history buffer for exact Red/Blue stop-loss lookback
   PushHistory(g_s1, g_s2, g_s3, h, lo);
}

bool UpdateIndicators(const datetime barOpenTime)
{
   if(g_indReady && barOpenTime == g_indLastBar) return true;
   int minP = MathMax(MathMax(InpBbPeriod, InpAtr1Period), MathMax(InpRiskAtrPeriod, MathMax(InpRf2Period, InpRf3Period)));

   if(g_indReady && barOpenTime > g_indLastBar)
   {
      datetime prevBarT = iTime(_Symbol, InpTimeframe, 2);
      if(prevBarT != g_indLastBar)
         g_indReady = false;
   }

   if(!g_indReady)
   {
      int avail = iBars(_Symbol, InpTimeframe);
      int count = MathMin(avail - 1, 5000);
      if(count < minP + 5) return false;

      datetime times[]; double highs[], lows[], closes[];
      ArraySetAsSeries(times, false); ArraySetAsSeries(highs, false);
      ArraySetAsSeries(lows, false);  ArraySetAsSeries(closes, false);
      if(CopyTime(_Symbol, InpTimeframe, 1, count, times) != count ||
         CopyHigh(_Symbol, InpTimeframe, 1, count, highs) != count ||
         CopyLow(_Symbol, InpTimeframe, 1, count, lows) != count ||
         CopyClose(_Symbol, InpTimeframe, 1, count, closes) != count)
         return false;

      double atr1 = 0.0, atrR = 0.0;
      double trSum1 = 0.0, trSumR = 0.0;
      for(int i = 1; i <= InpAtr1Period; i++)
         trSum1 += MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
      atr1 = trSum1 / (double)InpAtr1Period;

      for(int i = 1; i <= InpRiskAtrPeriod; i++)
         trSumR += MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
      atrR = trSumR / (double)InpRiskAtrPeriod;

      g_indInited    = false;
      g_emaInited    = false;
      g_prevAllLong  = false;
      g_prevAllShort = false;
      g_robotLong    = false;
      g_robotShort   = false;
      ResetHistoryBuffer(MathMax(600, InpRbLookbackMax + 20));

      int startKobe = minP;
      for(int i = 1; i < count; i++)
      {
         double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
         if(i > InpAtr1Period)
            atr1 = ((double)(InpAtr1Period - 1) * atr1 + tr) / (double)InpAtr1Period;
         if(i > InpRiskAtrPeriod)
            atrR = ((double)(InpRiskAtrPeriod - 1) * atrR + tr) / (double)InpRiskAtrPeriod;

         if(i >= startKobe)
         {
            double bbMid = 0.0, bbStd = 0.0;
            ComputeBbAt(closes, i, InpBbPeriod, bbMid, bbStd);
            StepKobeBar(closes[i], closes[i - 1], highs[i], lows[i], bbMid, bbStd, atr1);
         }
      }

      g_atr1       = atr1;
      g_atrRisk    = atrR;
      g_indLastBar = times[count - 1];
      g_indReady   = true;
      return true;
   }

   // Incremental 1-bar update on newly closed bar [1]
   int need = MathMax(InpBbPeriod, 2);
   double highs[], lows[], closes[];
   ArraySetAsSeries(highs, false); ArraySetAsSeries(lows, false); ArraySetAsSeries(closes, false);
   if(CopyHigh(_Symbol, InpTimeframe, 1, 2, highs) != 2 ||
      CopyLow(_Symbol, InpTimeframe, 1, 2, lows) != 2 ||
      CopyClose(_Symbol, InpTimeframe, 1, need, closes) != need)
      return false;

   double c     = closes[need - 1];
   double prevC = closes[need - 2];
   double h     = highs[1];
   double lo    = lows[1];
   double tr    = MathMax(h - lo, MathMax(MathAbs(h - prevC), MathAbs(lo - prevC)));

   g_atr1    = ((double)(InpAtr1Period - 1) * g_atr1 + tr) / (double)InpAtr1Period;
   g_atrRisk = ((double)(InpRiskAtrPeriod - 1) * g_atrRisk + tr) / (double)InpRiskAtrPeriod;

   double bbMid = 0.0, bbStd = 0.0;
   ComputeBbAt(closes, need - 1, InpBbPeriod, bbMid, bbStd);
   StepKobeBar(c, prevC, h, lo, bbMid, bbStd, g_atr1);
   g_indLastBar = barOpenTime;
   return true;
}

//+------------------------------------------------------------------+
//| Position helpers, close, preflight & broker hard stop sync       |
//+------------------------------------------------------------------+
bool MatchesEaPosition(const ulong ticket)
{
   if(PositionGetString(POSITION_SYMBOL) != _Symbol) return false;
   if(InpMagicNumber > 0 && (ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) return false;
   return true;
}

datetime BarOpenOf(const datetime ts)
{
   if(ts <= 0) return 0;
   int sh = iBarShift(_Symbol, InpTimeframe, ts, false);
   return (sh >= 0) ? iTime(_Symbol, InpTimeframe, sh) : 0;
}

int GetEaPositionEx(double &avgEntry, datetime &earliestOpen, ulong &posIdent,
                    double &totalVol, double &floatPnl, double &brokerSl)
{
   double netVol = 0, wPx = 0, absVol = 0;
   avgEntry = 0; earliestOpen = 0; posIdent = 0; totalVol = 0; floatPnl = 0; brokerSl = 0;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition(ticket)) continue;

      double vol = PositionGetDouble(POSITION_VOLUME);
      double px  = PositionGetDouble(POSITION_PRICE_OPEN);
      double sl  = PositionGetDouble(POSITION_SL);
      double pnl = PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
      datetime ot = (datetime)PositionGetInteger(POSITION_TIME);
      ulong pid  = (ulong)PositionGetInteger(POSITION_IDENTIFIER);
      ENUM_POSITION_TYPE pt = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);

      netVol   += (pt == POSITION_TYPE_BUY) ? vol : -vol;
      wPx      += px * vol;
      absVol   += vol;
      floatPnl += pnl;
      if(sl > 0.0 && brokerSl <= 0.0) brokerSl = sl;
      if(earliestOpen == 0 || ot < earliestOpen) { earliestOpen = ot; posIdent = pid; }
   }
   if(absVol > 0) avgEntry = wPx / absVol;
   totalVol = MathAbs(netVol);
   return (netVol > 1e-6) ? 1 : ((netVol < -1e-6) ? -1 : 0);
}

int GetEaPosition(double &avgEntry, datetime &earliestOpen, ulong &posIdent)
{
   double vol, pnl, sl;
   return GetEaPositionEx(avgEntry, earliestOpen, posIdent, vol, pnl, sl);
}

double ComputeEffectiveStop(const int dir)
{
   double stopPx = 0.0;
   if(InpUseRedBlueStop && g_rbStopPx > 0.0 && g_rbStopDir == dir)
      stopPx = g_rbStopPx;

   if(g_atrRisk > 1e-12 && (InpStopAtr > 0.0 || InpTrailAtr > 0.0))
   {
      if(dir > 0)
      {
         if(InpStopAtr > 0.0)
         {
            double s = g_entryPx - InpStopAtr * g_atrRisk;
            stopPx = (stopPx > 0.0) ? MathMax(stopPx, s) : s;
         }
         if(InpTrailAtr > 0.0)
         {
            double s = g_peakHigh - InpTrailAtr * g_atrRisk;
            stopPx = (stopPx > 0.0) ? MathMax(stopPx, s) : s;
         }
      }
      else if(dir < 0)
      {
         if(InpStopAtr > 0.0)
         {
            double s = g_entryPx + InpStopAtr * g_atrRisk;
            stopPx = (stopPx > 0.0) ? MathMin(stopPx, s) : s;
         }
         if(InpTrailAtr > 0.0)
         {
            double s = g_troughLow + InpTrailAtr * g_atrRisk;
            stopPx = (stopPx > 0.0) ? MathMin(stopPx, s) : s;
         }
      }
   }
   return stopPx;
}

bool CloseAllEaPositions(const string reason)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition(ticket)) continue;
      if(!g_trade.PositionClose(ticket))
         PrintFormat("[小科比7合1] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[小科比7合1] Closed #%I64u (%s)", ticket, reason);
   }
   double ep; datetime eo; ulong pid;
   bool flat = (GetEaPosition(ep, eo, pid) == 0);
   if(flat) ClearRbStopState();
   return flat;
}

void SyncHardStop(const int dir, const double rawSl)
{
   if(!InpBrokerHardStop || rawSl <= 0.0 || dir == 0) return;
   double tick = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double pt   = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   int digits  = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   double sl = (tick > 0) ? NormalizeDouble(MathRound(rawSl / tick) * tick, digits) : NormalizeDouble(rawSl, digits);

   double minDist    = MathMax((double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * pt, pt);
   double freezeDist = (double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_FREEZE_LEVEL) * pt;
   double refPx      = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_BID) : SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   if((dir > 0 && sl >= refPx - minDist) || (dir < 0 && sl <= refPx + minDist)) return;
   if(freezeDist > 0 && MathAbs(refPx - sl) <= freezeDist) return;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong t = PositionGetTicket(i);
      if(t == 0 || !PositionSelectByTicket(t)) continue;
      if(!MatchesEaPosition(t)) continue;
      double curSL = PositionGetDouble(POSITION_SL), curTP = PositionGetDouble(POSITION_TP);
      if(freezeDist > 0 && curSL > 0 && MathAbs(refPx - curSL) <= freezeDist) continue;
      if(MathAbs(curSL - sl) <= pt * 2.0) continue;
      if(!g_trade.PositionModify(t, sl, curTP))
         PrintFormat("[小科比7合1] SL sync warn #%I64u sl=%.2f: %u (%s)", t, sl, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
   }
}

bool OpenDirection(const int dir, const string tag, const double rbSl, const int rbAnchor, const int rbLookback)
{
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
   { PrintFormat("[小科比7合1] Spread %d > %d, skip %s", SymbolInfoInteger(_Symbol, SYMBOL_SPREAD), InpMaxSpreadPoints, tag); return false; }

   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   MqlTradeRequest req; MqlTradeCheckResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL; req.symbol = _Symbol; req.volume = InpLots; req.type = otype;
   req.price = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   req.magic = InpMagicNumber; req.deviation = InpSlippagePoints; req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   { PrintFormat("[小科比7合1] OrderCheck blocked: %u (%s)", res.retcode, res.comment); return false; }

   bool sent = (dir > 0) ? g_trade.Buy(InpLots, _Symbol, 0, 0, 0, tag) : g_trade.Sell(InpLots, _Symbol, 0, 0, 0, tag);
   if(!sent)
   { PrintFormat("[小科比7合1] Order failed: %u (%s)", g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription()); return false; }

   double ep; datetime eo; ulong pid;
   g_lastPosSign    = GetEaPosition(ep, eo, pid);
   g_posIdent       = pid;
   g_entryPx        = (ep > 0) ? ep : req.price;
   g_entryExactTime = (eo > 0) ? eo : TimeCurrent();
   g_entryBarTime   = BarOpenOf(g_entryExactTime);
   g_peakHigh       = g_entryPx;
   g_troughLow      = g_entryPx;

   if(InpUseRedBlueStop && rbSl > 0.0)
   {
      g_rbStopPx   = rbSl;
      g_rbAnchor   = rbAnchor;
      g_rbLookback = rbLookback;
      g_rbStopDir  = dir;
      PrintFormat("[小科比7合1] %s 开仓 @ %.2f | %s损 %.2f (锚定四合%d, 回溯-%d根K线)",
                  dir > 0 ? "多单" : "空单", g_entryPx, dir > 0 ? "蓝" : "红", g_rbStopPx, g_rbAnchor, g_rbLookback);
   }
   else
   {
      ClearRbStopState();
   }

   double effSl = ComputeEffectiveStop(dir);
   if(effSl > 0.0) SyncHardStop(dir, effSl);
   return true;
}

//+------------------------------------------------------------------+
//| Dark HUD Dashboard & Visual Red/Blue Stop-Loss Line              |
//+------------------------------------------------------------------+
string DirTag(const int d)
{
   return (d > 0) ? "多" : ((d < 0) ? "空" : "平");
}

string FormatCountdown(const datetime curBarOpen)
{
   if(curBarOpen <= 0) return "--:--";
   long rem = (long)(curBarOpen + PeriodSeconds(InpTimeframe)) - (long)TimeCurrent();
   if(rem < 0) rem = 0;
   return StringFormat("%02I64d:%02I64d", rem / 60, rem % 60);
}

string HudPrefix()
{
   return StringFormat("AuLabKobe_%I64u_", InpMagicNumber);
}

void UpsertHudBg(const string name, const int x, const int y, const int w, const int h)
{
   if(ObjectFind(0, name) < 0)
   {
      ObjectCreate(0, name, OBJ_RECTANGLE_LABEL, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_BORDER_TYPE, BORDER_FLAT);
      ObjectSetInteger(0, name, OBJPROP_BACK, false);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
      ObjectSetInteger(0, name, OBJPROP_ZORDER, 0);
   }
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_XSIZE, w);
   ObjectSetInteger(0, name, OBJPROP_YSIZE, h);
   ObjectSetInteger(0, name, OBJPROP_BGCOLOR, C'18,23,32');
   ObjectSetInteger(0, name, OBJPROP_BORDER_COLOR, C'58,74,98');
}

void UpsertHudLabel(const string name, const int x, const int y, const string text, const color clr, const int fontSize = 9, const bool bold = false)
{
   if(ObjectFind(0, name) < 0)
   {
      ObjectCreate(0, name, OBJ_LABEL, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_ANCHOR, ANCHOR_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_BACK, false);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
      ObjectSetInteger(0, name, OBJPROP_ZORDER, 1);
      ObjectSetString(0, name, OBJPROP_FONT, bold ? "Microsoft YaHei Bold" : "Microsoft YaHei");
   }
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, fontSize);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetString(0, name, OBJPROP_TEXT, text);
}

void UpdateChartStopLine(const int posSign, const double stopPx)
{
   string lineName = HudPrefix() + "RbStopLine";
   if(!InpShowStopLine || posSign == 0 || stopPx <= 0.0)
   {
      if(ObjectFind(0, lineName) >= 0) ObjectDelete(0, lineName);
      return;
   }
   if(ObjectFind(0, lineName) < 0)
   {
      ObjectCreate(0, lineName, OBJ_HLINE, 0, 0, stopPx);
      ObjectSetInteger(0, lineName, OBJPROP_STYLE, STYLE_DASH);
      ObjectSetInteger(0, lineName, OBJPROP_WIDTH, 2);
      ObjectSetInteger(0, lineName, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, lineName, OBJPROP_BACK, false);
   }
   color lineClr = (posSign > 0) ? clrDodgerBlue : clrTomato;
   string desc = (g_rbAnchor > 0)
                 ? StringFormat("%s损 %.2f (四合%d -%d根)", posSign > 0 ? "蓝" : "红", stopPx, g_rbAnchor, g_rbLookback)
                 : StringFormat("止损 %.2f", stopPx);
   ObjectSetDouble(0, lineName, OBJPROP_PRICE, stopPx);
   ObjectSetInteger(0, lineName, OBJPROP_COLOR, lineClr);
   ObjectSetString(0, lineName, OBJPROP_TEXT, desc);
}

void RenderStatusDashboard()
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;

   double entryPx, curVol, floatPnl, brokerSl;
   datetime eo; ulong pid;
   int posSign = GetEaPositionEx(entryPx, eo, pid, curVol, floatPnl, brokerSl);
   double effSl = (posSign != 0) ? ComputeEffectiveStop(posSign) : 0.0;
   UpdateChartStopLine(posSign, effSl);

   string pfx = HudPrefix();
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   bool isHedgeAcct = (AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING);
   string modeTag = (InpMagicNumber > 0) ? StringFormat("锁仓隔离 Magic:%I64u", InpMagicNumber) : (isHedgeAcct ? "⚠锁仓账Magic=0" : "净持仓模式");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx + "Hud_");
      string slBrief = (posSign != 0 && effSl > 0.0) ? StringFormat(" | %s损: %.2f", posSign > 0 ? "蓝" : "红", effSl) : "";
      Comment(StringFormat("小科比7合1(红蓝止损) %s (%s) | %s | 现价: %.2f%s | 倒计时: %s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, bid, slBrief, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Hud_Bg", 14, 24, 488, 198);
   color titleClr = (InpMagicNumber == 0 && isHedgeAcct) ? clrOrangeRed : clrWhite;
   UpsertHudLabel(pfx + "Hud_Title", 26, 32,
                  StringFormat("小科比7合1 · 红蓝止损版  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  titleClr, 9, true);

   if(!g_indReady)
   {
      UpsertHudLabel(pfx + "Hud_R1", 26, 58, "状态: 正在预热历史 K 线与四合1/2/3趋势线...", clrGold, 9, true);
      UpsertHudLabel(pfx + "Hud_R2", 26, 82, StringFormat("持仓: %s  |  现价: %.2f", posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), bid), clrSilver, 9);
      UpsertHudLabel(pfx + "Hud_R3", 26, 106, StringFormat("点差: %d/%d  |  K线倒计时: %s", spread, InpMaxSpreadPoints, cd), clrSilver, 9);
      ChartRedraw(0);
      return;
   }

   bool allLong  = (g_d1 == 1  && g_d2 == 1  && g_d3 == 1);
   bool allShort = (g_d1 == -1 && g_d2 == -1 && g_d3 == -1);
   string alignStr = allLong ? "三线同多 (机器人v4.1 多头区)" : (allShort ? "三线同空 (机器人v4.1 空头区)" : "分歧观望 (等待三线首次同向亮灯)");
   color alignClr  = allLong ? clrLimeGreen : (allShort ? clrTomato : clrGold);
   string emaStr   = (InpEmaFilterPeriod > 0) ? StringFormat(" | EMA%d=%.2f", InpEmaFilterPeriod, g_emaFilter) : "";
   UpsertHudLabel(pfx + "Hud_R1", 26, 58, "方向状态: " + alignStr + emaStr, alignClr, 9, true);

   if(posSign != 0)
   {
      color pnlClr = (floatPnl >= 0.0) ? clrLimeGreen : clrTomato;
      UpsertHudLabel(pfx + "Hud_R2", 26, 82,
                     StringFormat("持仓: %s %.2f手 @ %.2f  |  现价: %.2f  |  浮盈: %+.2f",
                                  posSign > 0 ? "多单" : "空单", curVol, entryPx, bid, floatPnl),
                     pnlClr, 9);
   }
   else
   {
      UpsertHudLabel(pfx + "Hud_R2", 26, 82,
                     StringFormat("持仓: 空仓待机  |  现价: %.2f (等待三线共振信号)", bid),
                     clrSilver, 9);
   }

   // Row 3: Red/Blue stop-loss line status
   if(posSign != 0 && effSl > 0.0)
   {
      double dist = (posSign > 0) ? (bid - effSl) : (effSl - bid);
      string syncTag = (brokerSl > 0.0) ? "服务端SL已同步" : (InpBrokerHardStop ? "待同步SL" : "本地风控");
      string srcTag  = (g_rbStopPx > 0.0 && g_rbAnchor > 0)
                       ? StringFormat("锚定四合%d · -%d根", g_rbAnchor, g_rbLookback)
                       : "恢复/ATR止损";
      color slClr    = (posSign > 0) ? clrDeepSkyBlue : clrTomato;
      UpsertHudLabel(pfx + "Hud_R3", 26, 106,
                     StringFormat("%s线止损: 损%.2f  (%s | 距现价 %.2f | %s)",
                                  posSign > 0 ? "蓝" : "红", effSl, srcTag, dist, syncTag),
                     slClr, 9, true);
   }
   else if(InpUseRedBlueStop)
   {
      UpsertHudLabel(pfx + "Hud_R3", 26, 106,
                     StringFormat("红蓝止损: 已启用 (最远线影线回溯≤%d根 | %s)",
                                  InpRbLookbackMax, InpBrokerHardStop ? "同步服务端SL" : "EA本地触发"),
                     clrDeepSkyBlue, 9);
   }
   else
   {
      UpsertHudLabel(pfx + "Hud_R3", 26, 106,
                     "红蓝止损: 已关闭 (当前为纯三线同向反手模式)",
                     clrDarkGray, 9);
   }

   // Row 4: Core 3 trend lines
   UpsertHudLabel(pfx + "Hud_R4", 26, 130,
                  StringFormat("四合1: %.2f(%s)  |  四合2: %.2f(%s)  |  四合3: %.2f(%s)",
                               g_s1, DirTag(g_d1), g_s2, DirTag(g_d2), g_s3, DirTag(g_d3)),
                  clrLightSteelBlue, 9);

   // Row 5: Volatility & execution mode
   string rbMode = InpRbIntradayStop ? "盘中触线止损" : "收盘破线止损";
   string atrEx  = (InpStopAtr > 0.0 || InpTrailAtr > 0.0)
                   ? StringFormat(" | 附加ATR止损=%.1f/吊灯=%.1f", InpStopAtr, InpTrailAtr) : "";
   UpsertHudLabel(pfx + "Hud_R5", 26, 154,
                  StringFormat("ATR(%d): %.2f  |  触发: %s%s", InpRiskAtrPeriod, g_atrRisk, rbMode, atrEx),
                  clrSilver, 9);

   // Row 6: Footer
   UpsertHudLabel(pfx + "Hud_R6", 26, 178,
                  StringFormat("点差: %d/%d  |  K线倒计时: %s  |  固定手数: %.2f  |  Magic: %I64u",
                               spread, InpMaxSpreadPoints, cd, InpLots, InpMagicNumber),
                  clrDarkGray, 9);
   ChartRedraw(0);
}

//+------------------------------------------------------------------+
//| Lifecycle: OnInit / OnDeinit / OnTick                            |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpBbPeriod < 5 || InpAtr1Period < 2 || InpRf2Period < 2 || InpRf3Period < 2 ||
      InpRf3AvSamples < 1 || InpRiskAtrPeriod < 2 || InpBbMult <= 0 || InpRf2Mult <= 0 ||
      InpRf3Mult <= 0 || InpRbLookbackMax < 1)
   { Alert("[小科比7合1] 参数无效，请检查周期、倍数与回溯参数设置。"); return INIT_PARAMETERS_INCORRECT; }

   if(!ValidateFixedLots(InpLots))
   { Alert(StringFormat("[小科比7合1] %s 不支持固定 %.2f 手", _Symbol, InpLots)); return INIT_PARAMETERS_INCORRECT; }

   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   if(GlobalVariableCheck(GvKey("PosIdent")))  g_posIdent    = (ulong)GlobalVariableGet(GvKey("PosIdent"));
   if(GlobalVariableCheck(GvKey("PendingEx"))) g_pendingExit = (GlobalVariableGet(GvKey("PendingEx")) > 0.5);

   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0) UpdateIndicators(g_lastBarTime);

   double ep, vol, pnl, bsl; datetime eo; ulong pid;
   g_lastPosSign = GetEaPositionEx(ep, eo, pid, vol, pnl, bsl);
   if(g_lastPosSign != 0)
   {
      ulong savedPid   = g_posIdent;
      g_posIdent       = pid;
      g_entryPx        = ep;
      g_entryExactTime = eo;
      g_entryBarTime   = BarOpenOf(eo);
      g_peakHigh       = ep;
      g_troughLow      = ep;
      ClearRbStopState();

      if(savedPid == pid)
      {
         if(GlobalVariableCheck(GvKey("PeakHigh")))  g_peakHigh   = MathMax(g_peakHigh, GlobalVariableGet(GvKey("PeakHigh")));
         if(GlobalVariableCheck(GvKey("TroughLow"))) g_troughLow  = MathMin(g_troughLow, GlobalVariableGet(GvKey("TroughLow")));
         if(GlobalVariableCheck(GvKey("RbStopPx")))  g_rbStopPx   = GlobalVariableGet(GvKey("RbStopPx"));
         if(GlobalVariableCheck(GvKey("RbAnchor")))  g_rbAnchor   = (int)GlobalVariableGet(GvKey("RbAnchor"));
         if(GlobalVariableCheck(GvKey("RbLookback")))g_rbLookback = (int)GlobalVariableGet(GvKey("RbLookback"));
         if(GlobalVariableCheck(GvKey("RbStopDir"))) g_rbStopDir  = (int)GlobalVariableGet(GvKey("RbStopDir"));
      }
      if(g_rbStopPx <= 0.0 && bsl > 0.0)
      {
         g_rbStopPx  = bsl;
         g_rbStopDir = g_lastPosSign;
      }
   }
   else
   {
      ClearRbStopState();
   }

   g_initialized = true;
   SaveState();
   RenderStatusDashboard();
   PrintFormat("[小科比7合1 v2.0 红蓝止损版] Ready %s %s | RBStop=%s(max=%d,intraday=%s,brokerSL=%s) | Lots=%.2f Magic=%I64u",
               _Symbol, EnumToString(InpTimeframe),
               InpUseRedBlueStop ? "ON" : "OFF", InpRbLookbackMax,
               InpRbIntradayStop ? "ON" : "OFF", InpBrokerHardStop ? "ON" : "OFF",
               InpLots, InpMagicNumber);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   if(g_initialized && reason != REASON_INITFAILED) SaveState();
   ObjectsDeleteAll(0, HudPrefix());
   Comment("");
}

void OnTick()
{
   if(!g_initialized) return;

   if(g_pendingExit)
   {
      if(!CloseAllEaPositions("retry pending exit")) return;
      g_pendingExit = false; g_lastPosSign = 0; g_posIdent = 0;
      SaveState();
      RenderStatusDashboard();
      return;
   }

   // Real-time intraday Red/Blue stop-loss guard & broker SL sync
   if(InpUseRedBlueStop && g_rbStopPx > 0.0 && g_lastPosSign != 0 && g_rbStopDir == g_lastPosSign)
   {
      double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
      double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
      if(InpRbIntradayStop)
      {
         bool hit = (g_lastPosSign > 0 && bid > 0.0 && bid <= g_rbStopPx) ||
                    (g_lastPosSign < 0 && ask > 0.0 && ask >= g_rbStopPx);
         if(hit)
         {
            string tag = (g_lastPosSign > 0) ? "rb_blue_stop_intraday" : "rb_red_stop_intraday";
            if(!CloseAllEaPositions(tag)) g_pendingExit = true;
            else { g_lastPosSign = 0; g_posIdent = 0; }
            SaveState();
            RenderStatusDashboard();
            return;
         }
      }
   }

   datetime barTime = iTime(_Symbol, InpTimeframe, 1);
   if(barTime <= 0 || barTime == g_lastBarTime)
   {
      if(!MQLInfoInteger(MQL_TESTER) || MQLInfoInteger(MQL_VISUAL_MODE))
      {
         datetime nowTs = TimeCurrent();
         if(nowTs != g_lastCommentTs)
         {
            g_lastCommentTs = nowTs;
            if(!g_indReady && g_lastBarTime > 0) UpdateIndicators(g_lastBarTime);
            double ep; datetime eo; ulong pid;
            int curSign = GetEaPosition(ep, eo, pid);
            if(curSign == 0 && g_lastPosSign != 0)
            {
               g_lastPosSign = 0; g_posIdent = 0;
               ClearRbStopState();
               SaveState();
            }
            else if(curSign != 0)
            {
               double effSl = ComputeEffectiveStop(curSign);
               if(effSl > 0.0) SyncHardStop(curSign, effSl);
            }
            RenderStatusDashboard();
         }
      }
      return;
   }

   if(!UpdateIndicators(barTime)) return;

   double closePx = iClose(_Symbol, InpTimeframe, 1);
   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
   if(closePx <= 0.0) { g_lastBarTime = barTime; return; }

   double entryPx; datetime eo; ulong pid;
   int posSign = GetEaPosition(entryPx, eo, pid);
   if(posSign != g_lastPosSign || (pid != 0 && pid != g_posIdent))
   {
      g_lastPosSign    = posSign;
      g_posIdent       = pid;
      g_entryPx        = (posSign != 0) ? entryPx : 0.0;
      g_entryExactTime = eo;
      g_entryBarTime   = BarOpenOf(eo);
      g_peakHigh       = (posSign != 0) ? entryPx : 0.0;
      g_troughLow      = (posSign != 0) ? entryPx : 0.0;
      if(posSign == 0) ClearRbStopState();
   }

   bool isPreFill = (g_entryBarTime > 0 && barTime < g_entryBarTime);

   // 1. Close-based Red/Blue stop (when InpRbIntradayStop=false) & optional ATR/Chandelier risk exit
   if(posSign != 0 && !isPreFill)
   {
      if(g_entryBarTime == 0 || barTime > g_entryBarTime || (g_entryExactTime - g_entryBarTime <= 2))
      {
         if(posSign > 0) g_peakHigh  = MathMax(g_peakHigh, highPx);
         else            g_troughLow = MathMin(g_troughLow, lowPx);
      }

      // Close-based Red/Blue stop check
      if(InpUseRedBlueStop && !InpRbIntradayStop && g_rbStopPx > 0.0 && g_rbStopDir == posSign)
      {
         if((posSign > 0 && closePx <= g_rbStopPx) || (posSign < 0 && closePx >= g_rbStopPx))
         {
            string tag = (posSign > 0) ? "rb_blue_stop_close" : "rb_red_stop_close";
            if(!CloseAllEaPositions(tag)) g_pendingExit = true;
            else { g_lastPosSign = 0; g_posIdent = 0; }
            g_lastBarTime = barTime;
            SaveState();
            RenderStatusDashboard();
            return;
         }
      }

      // Optional ATR hard stop / Chandelier trail exit
      if(g_atrRisk > 1e-12 && (InpStopAtr > 0.0 || InpTrailAtr > 0.0))
      {
         double atrStop = 0.0;
         if(posSign > 0)
         {
            if(InpStopAtr > 0.0)  atrStop = g_entryPx - InpStopAtr * g_atrRisk;
            if(InpTrailAtr > 0.0) atrStop = (atrStop > 0.0) ? MathMax(atrStop, g_peakHigh - InpTrailAtr * g_atrRisk)
                                                            : (g_peakHigh - InpTrailAtr * g_atrRisk);
            if(closePx <= atrStop)
            {
               if(!CloseAllEaPositions("kobe7in1_long_atr_stop")) g_pendingExit = true;
               else { g_lastPosSign = 0; g_posIdent = 0; }
               g_lastBarTime = barTime;
               SaveState();
               RenderStatusDashboard();
               return;
            }
         }
         else
         {
            if(InpStopAtr > 0.0)  atrStop = g_entryPx + InpStopAtr * g_atrRisk;
            if(InpTrailAtr > 0.0) atrStop = (atrStop > 0.0) ? MathMin(atrStop, g_troughLow + InpTrailAtr * g_atrRisk)
                                                            : (g_troughLow + InpTrailAtr * g_atrRisk);
            if(closePx >= atrStop)
            {
               if(!CloseAllEaPositions("kobe7in1_short_atr_stop")) g_pendingExit = true;
               else { g_lastPosSign = 0; g_posIdent = 0; }
               g_lastBarTime = barTime;
               SaveState();
               RenderStatusDashboard();
               return;
            }
         }
      }

      double effSl = ComputeEffectiveStop(posSign);
      if(effSl > 0.0) SyncHardStop(posSign, effSl);
   }

   g_lastBarTime = barTime;
   if(isPreFill) { SaveState(); RenderStatusDashboard(); return; }

   // 2. Optional 科比1 EMA filter
   bool allowLong  = (InpEmaFilterPeriod <= 0) || (closePx > g_emaFilter);
   bool allowShort = (InpEmaFilterPeriod <= 0) || (closePx < g_emaFilter);

   // 3. 机器人 v4.1 三线首次同向亮灯执行 + 原版红/蓝止损线锁定
   if(g_robotLong)
   {
      if(allowLong && posSign <= 0)
      {
         double rbSl = 0.0; int rbAnc = 0, rbLb = 0;
         if(InpUseRedBlueStop) CalcRedBlueStop(1, rbSl, rbAnc, rbLb);

         bool ok = true;
         if(posSign < 0) { ok = CloseAllEaPositions("robot_v41_long_rev"); if(!ok) g_pendingExit = true; }
         if(ok) OpenDirection(1, "Kobe7in1_Long", rbSl, rbAnc, rbLb);
      }
      else if(posSign < 0)
      {
         if(!CloseAllEaPositions("robot_v41_long_flat")) g_pendingExit = true;
      }
   }
   else if(g_robotShort)
   {
      if(allowShort && posSign >= 0)
      {
         double rbSl = 0.0; int rbAnc = 0, rbLb = 0;
         if(InpUseRedBlueStop) CalcRedBlueStop(-1, rbSl, rbAnc, rbLb);

         bool ok = true;
         if(posSign > 0) { ok = CloseAllEaPositions("robot_v41_short_rev"); if(!ok) g_pendingExit = true; }
         if(ok) OpenDirection(-1, "Kobe7in1_Short", rbSl, rbAnc, rbLb);
      }
      else if(posSign > 0)
      {
         if(!CloseAllEaPositions("robot_v41_short_flat")) g_pendingExit = true;
      }
   }
   else if(InpExitOnLine1Flip)
   {
      if(posSign > 0 && g_d1 < 0)
      {
         if(!CloseAllEaPositions("line1_flip_flat")) g_pendingExit = true;
      }
      else if(posSign < 0 && g_d1 > 0)
      {
         if(!CloseAllEaPositions("line1_flip_flat")) g_pendingExit = true;
      }
   }

   RenderStatusDashboard();
   SaveState();
}
//+------------------------------------------------------------------+
