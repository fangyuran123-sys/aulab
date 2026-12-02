//+------------------------------------------------------------------+
//|                                       AuLab_SmcSweep_XAU_1h.mq5  |
//|   1:1 port of AuLab builtin_smc_sweep (IS/OOS + Multi-Start #1)  |
//|  Default: Sweep+FVG 1h (fvg=true, lb=10, EMA 15/50, tr=3.5)      |
//|  M15 Mode: Timeframe=M15, InpMinFvgScore=55 (+21.67% 2M Sharpe2.9)|
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "2.10"
#property description "SMC 流动性扫荡 + FVG 五维评分 + 可视化仪表盘/结构画线 (固定0.04手)"

#include <Trade/Trade.mqh>

//--- Input parameters (Default = 1h Sweep+FVG Champion; set InpUseFvg=false for Pure Sweep)
input double          InpLots                  = 0.04;         // 固定下单手数
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (H1 冠军; M15 建议配 MinFvgScore=55)
input int             InpSweepLookback         = 10;           // 扫荡回看根数 (纯扫荡版改 15)
input int             InpEmaFast               = 15;           // 顺势快线 EMA (纯扫荡版改 30)
input int             InpEmaSlow               = 50;           // 顺势慢线 EMA (纯扫荡版改 100)
input bool            InpUseFvg                = true;         // 启用 FVG 融合 (true=融合, false=纯扫荡)
input double          InpMinGapAtr             = 0.25;         // FVG 最小缺口 ATR 倍数
input int             InpFvgMaxAge             = 24;           // FVG 有效寿命 (K线根数)
input int             InpMinFvgScore           = 0;            // FVG 最低五维评分 (0=无门槛1h冠军; M15推荐设 55)
input bool            InpUseKillzone           = false;        // 核心时段过滤 (true=仅伦敦07-11/纽约12:30-17:00 UTC)
input int             InpBrokerBaseUtcOffset   = 2;            // 券商冬季UTC偏移 (主流MT5填+2; 纯UTC填0)
input bool            InpBrokerFollowsUsDst    = true;         // 券商夏令时是否随美东同步+1h
input double          InpStopAtr               = 2.0;          // 初始结构止损 ATR 倍数
input double          InpBeAtr                 = 0.0;          // 保本触发 ATR 倍数 (0=禁用)
input double          InpTrailAtr              = 3.5;          // 吊灯追踪止损 ATR 倍数 (纯扫荡版改 5.5)
input int             InpAtrPeriod             = 14;           // Wilder ATR 周期
input ulong           InpMagicNumber           = 0;            // EA Magic号 (0=Netting单EA管理全仓; >0按Magic隔离)
input bool            InpBrokerHardStop        = false;        // false=按K线收盘触发止损(与回测一致); true=同步服务器硬止损
input int             InpMaxSpreadPoints       = 80;           // 实盘最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示左上角图形化状态面板
input bool            InpShowChartVisuals      = true;         // 主图绘制 EMA / 扫荡轨 / FVG矩形 / 保护线
input int             InpVisualEmaBars         = 100;          // 主图 EMA 曲线绘制根数

struct FvgZone
{
   int      dir;
   double   top;
   double   bot;
   datetime createdTime;
   bool     used;
   double   staticScore;
};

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
double                  g_slPx           = 0.0;
double                  g_peak           = 0.0;
double                  g_trough         = 0.0;
bool                    g_pendingExit    = false;
datetime                g_lastUsedFvgTs  = 0;
int                     g_lastSweepDir   = 0;
datetime                g_lastSweepTime  = 0;

// Incremental indicators (Wilder SMMA ATR + Backtrader EMA)
bool                    g_indReady       = false;
double                  g_wilderAtr      = 0.0;
double                  g_emaFastVal     = 0.0;
double                  g_emaSlowVal     = 0.0;
datetime                g_indLastBar     = 0;
FvgZone                 g_fvgs[];

//+//----------------------------------------------------------------+
//| State persistence (isolated Live vs Strategy Tester & Magic)     |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_SmcSweep_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("PosIdent"),   (double)g_posIdent);
   GlobalVariableSet(GvKey("LastSign"),   (double)g_lastPosSign);
   GlobalVariableSet(GvKey("StructSL"),   g_slPx);
   GlobalVariableSet(GvKey("Peak"),       g_peak);
   GlobalVariableSet(GvKey("Trough"),     g_trough);
   GlobalVariableSet(GvKey("PendingEx"),  g_pendingExit ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("LastFvgTs"),  (double)g_lastUsedFvgTs);
   GlobalVariableSet(GvKey("LastSwDir"),  (double)g_lastSweepDir);
   GlobalVariableSet(GvKey("LastSwTs"),   (double)g_lastSweepTime);
}

//+//----------------------------------------------------------------+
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

//+//----------------------------------------------------------------+
//| UTC & Killzone Helpers (London 07-11 UTC, NY 12:30-17:00 UTC)    |
//+------------------------------------------------------------------+
int NthSundayOfMonth(const int y, const int m, const int nth)
{
   MqlDateTime s; ZeroMemory(s);
   s.year = y; s.mon = m; s.day = 1;
   TimeToStruct(StructToTime(s), s);
   int firstSun = (s.day_of_week == 0) ? 1 : (8 - s.day_of_week);
   return firstSun + (nth - 1) * 7;
}

bool IsUsDstUtc(const datetime utcTs)
{
   MqlDateTime u; TimeToStruct(utcTs, u);
   if(u.mon > 3 && u.mon < 11) return true;
   if(u.mon < 3 || u.mon > 11) return false;
   if(u.mon == 3)
   {
      int d = NthSundayOfMonth(u.year, 3, 2);
      return (u.day > d || (u.day == d && u.hour >= 7));
   }
   int d = NthSundayOfMonth(u.year, 11, 1);
   return (u.day < d || (u.day == d && u.hour < 6));
}

datetime BrokerToUtcTime(const datetime brokerTs)
{
   int off = InpBrokerBaseUtcOffset;
   if(InpBrokerFollowsUsDst && IsUsDstUtc(brokerTs - InpBrokerBaseUtcOffset * 3600))
      off += 1;
   return brokerTs - off * 3600;
}

bool InKillzone(const datetime closedBarBroker)
{
   if(!InpUseKillzone) return true;
   datetime utcTs = BrokerToUtcTime(closedBarBroker);
   MqlDateTime u; TimeToStruct(utcTs, u);
   int sec = u.hour * 3600 + u.min * 60 + u.sec;
   return ((sec >= 7 * 3600 && sec <= 11 * 3600) || (sec >= 12 * 3600 + 30 * 60 && sec <= 17 * 3600));
}

//+//----------------------------------------------------------------+
//| Indicators & 5-Factor FVG Scoring (1:1 AuLab SmcSweepStrategy)   |
//+------------------------------------------------------------------+
double ScoreFvgStatic(const int fvgDir, const double top, const double bot, const double atrVal,
                      const double prevHi, const double prevLo,
                      const double o1, const double c1, const double o2, const double h2, const double l2, const double c2,
                      const datetime barTs)
{
   double gap = MathMax(0.0, top - bot);
   double gapScore = MathMin(25.0, MathMax(5.0, 25.0 * (gap / MathMax(1e-9, atrVal)) / 1.2));

   double bodyRatio = MathAbs(c2 - o2) / MathMax(1e-9, h2 - l2);
   double bodyScore = MathMin(20.0, MathMax(0.0, ((bodyRatio - 0.30) / 0.55) * 20.0));

   double rangeMid = 0.5 * (prevHi + prevLo);
   double gapMid   = 0.5 * (top + bot);
   double zoneScore = ((fvgDir == 1 && gapMid <= rangeMid) || (fvgDir == -1 && gapMid >= rangeMid)) ? 10.0 : 0.0;

   bool hasOb = (fvgDir == 1 && c1 < o1) || (fvgDir == -1 && c1 > o1);
   int swShift = (g_lastSweepTime > 0) ? iBarShift(_Symbol, InpTimeframe, g_lastSweepTime, false) : 9999;
   int barShift = iBarShift(_Symbol, InpTimeframe, barTs, false);
   int swAge = (swShift >= 0 && barShift >= 0) ? (swShift - barShift) : 9999;
   bool hasRecentSweep = (g_lastSweepDir == fvgDir && swAge >= 0 && swAge <= 3);
   double confScore = (hasOb || hasRecentSweep) ? 10.0 : 0.0;

   return gapScore + bodyScore + zoneScore + confScore;
}

void UpdateFvgList(const double high, const double low, const double close, const datetime barTs,
                   const double o1, const double h1, const double l1, const double c1,
                   const double o2, const double h2, const double l2, const double c2,
                   const double atrVal, const double prevHi, const double prevLo, const int ageRefOffset = -1)
{
   double minGap = atrVal * InpMinGapAtr;
   if(low > h1 && (low - h1) >= minGap && c2 > o2)
   {
      int sz = ArraySize(g_fvgs);
      ArrayResize(g_fvgs, sz + 1);
      g_fvgs[sz].dir = 1; g_fvgs[sz].top = low; g_fvgs[sz].bot = h1;
      g_fvgs[sz].createdTime = barTs;
      g_fvgs[sz].used = (barTs <= g_lastUsedFvgTs);
      g_fvgs[sz].staticScore = ScoreFvgStatic(1, low, h1, atrVal, prevHi, prevLo, o1, c1, o2, h2, l2, c2, barTs);
   }
   else if(high < l1 && (l1 - high) >= minGap && c2 < o2)
   {
      int sz = ArraySize(g_fvgs);
      ArrayResize(g_fvgs, sz + 1);
      g_fvgs[sz].dir = -1; g_fvgs[sz].top = l1; g_fvgs[sz].bot = high;
      g_fvgs[sz].createdTime = barTs;
      g_fvgs[sz].used = (barTs <= g_lastUsedFvgTs);
      g_fvgs[sz].staticScore = ScoreFvgStatic(-1, l1, high, atrVal, prevHi, prevLo, o1, c1, o2, h2, l2, c2, barTs);
   }

   for(int i = ArraySize(g_fvgs) - 1; i >= 0; i--)
   {
      bool expired = false;
      if(ageRefOffset < 0)
      {
         int sh = iBarShift(_Symbol, InpTimeframe, g_fvgs[i].createdTime, false);
         int age = (sh >= 1) ? (sh - 1) : 0;
         expired = (age > InpFvgMaxAge);
      }
      else
      {
         int approxAge = (int)((barTs - g_fvgs[i].createdTime) / MathMax(60, PeriodSeconds(InpTimeframe)));
         expired = (approxAge > InpFvgMaxAge);
      }

      bool mitigated = ((g_fvgs[i].dir == 1 && close < g_fvgs[i].bot) ||
                        (g_fvgs[i].dir == -1 && close > g_fvgs[i].top));
      if(g_fvgs[i].used || expired || (mitigated && g_fvgs[i].createdTime != barTs))
      {
         for(int j = i; j < ArraySize(g_fvgs) - 1; j++) g_fvgs[j] = g_fvgs[j + 1];
         ArrayResize(g_fvgs, ArraySize(g_fvgs) - 1);
      }
   }
}

bool UpdateIndicators(const datetime barOpenTime)
{
   if(g_indReady && barOpenTime <= g_indLastBar) return true;

   if(!g_indReady)
   {
      int avail = iBars(_Symbol, InpTimeframe);
      int count = MathMin(avail - 1, 5000);
      int need = MathMax(InpAtrPeriod + 2, MathMax(InpEmaFast, MathMax(InpEmaSlow, InpSweepLookback)) + 3);
      if(count < need) return false;

      datetime times[]; double opens[], highs[], lows[], closes[];
      ArraySetAsSeries(times, false); ArraySetAsSeries(opens, false);
      ArraySetAsSeries(highs, false); ArraySetAsSeries(lows, false);
      ArraySetAsSeries(closes, false);
      if(CopyTime(_Symbol, InpTimeframe, 1, count, times) != count ||
         CopyOpen(_Symbol, InpTimeframe, 1, count, opens) != count ||
         CopyHigh(_Symbol, InpTimeframe, 1, count, highs) != count ||
         CopyLow(_Symbol, InpTimeframe, 1, count, lows) != count ||
         CopyClose(_Symbol, InpTimeframe, 1, count, closes) != count)
         return false;

      double trSum = 0.0;
      for(int i = 1; i <= InpAtrPeriod; i++)
         trSum += MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
      double atr = trSum / (double)InpAtrPeriod;
      for(int i = InpAtrPeriod + 1; i < count; i++)
      {
         double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
         atr = ((InpAtrPeriod - 1.0) * atr + tr) / (double)InpAtrPeriod;
      }

      double emaF = 0.0, emaS = 0.0;
      for(int i = 0; i < InpEmaFast; i++) emaF += closes[i];
      emaF /= (double)InpEmaFast;
      double alphaF = 2.0 / ((double)InpEmaFast + 1.0);
      for(int i = InpEmaFast; i < count; i++) emaF += alphaF * (closes[i] - emaF);

      for(int i = 0; i < InpEmaSlow; i++) emaS += closes[i];
      emaS /= (double)InpEmaSlow;
      double alphaS = 2.0 / ((double)InpEmaSlow + 1.0);
      for(int i = InpEmaSlow; i < count; i++) emaS += alphaS * (closes[i] - emaS);

      ArrayResize(g_fvgs, 0);
      if(InpUseFvg)
      {
         int replayStart = MathMax(MathMax(InpAtrPeriod + 1, InpSweepLookback + 2), count - InpFvgMaxAge - 2);
         double rAtr = trSum / (double)InpAtrPeriod;
         for(int i = InpAtrPeriod + 1; i < replayStart; i++)
         {
            double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
            rAtr = ((InpAtrPeriod - 1.0) * rAtr + tr) / (double)InpAtrPeriod;
         }
         for(int i = replayStart; i < count; i++)
         {
            if(i >= InpAtrPeriod + 1)
            {
               double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
               rAtr = ((InpAtrPeriod - 1.0) * rAtr + tr) / (double)InpAtrPeriod;
            }
            double pHi = highs[i - 1], pLo = lows[i - 1];
            for(int k = MathMax(0, i - InpSweepLookback); k < i; k++)
            {
               if(highs[k] > pHi) pHi = highs[k];
               if(lows[k] < pLo)  pLo = lows[k];
            }
            if(lows[i] < pLo && closes[i] > pLo && closes[i] > opens[i]) { g_lastSweepDir = 1; g_lastSweepTime = times[i]; }
            else if(highs[i] > pHi && closes[i] < pHi && closes[i] < opens[i]) { g_lastSweepDir = -1; g_lastSweepTime = times[i]; }

            UpdateFvgList(highs[i], lows[i], closes[i], times[i],
                          opens[i - 2], highs[i - 2], lows[i - 2], closes[i - 2],
                          opens[i - 1], highs[i - 1], lows[i - 1], closes[i - 1],
                          rAtr, pHi, pLo, i);
         }
      }

      g_wilderAtr  = atr;
      g_emaFastVal = emaF;
      g_emaSlowVal = emaS;
      g_indLastBar = times[count - 1];
      g_indReady   = true;
      return true;
   }

   double highs[], lows[], closes[], opens[];
   ArraySetAsSeries(highs, false); ArraySetAsSeries(lows, false);
   ArraySetAsSeries(closes, false); ArraySetAsSeries(opens, false);
   if(CopyOpen(_Symbol, InpTimeframe, 1, 3, opens) != 3 ||
      CopyHigh(_Symbol, InpTimeframe, 1, 3, highs) != 3 ||
      CopyLow(_Symbol, InpTimeframe, 1, 3, lows) != 3 ||
      CopyClose(_Symbol, InpTimeframe, 1, 3, closes) != 3)
      return false;

   double tr = MathMax(highs[2] - lows[2], MathMax(MathAbs(highs[2] - closes[1]), MathAbs(lows[2] - closes[1])));
   g_wilderAtr = ((InpAtrPeriod - 1.0) * g_wilderAtr + tr) / (double)InpAtrPeriod;
   g_emaFastVal += (2.0 / ((double)InpEmaFast + 1.0)) * (closes[2] - g_emaFastVal);
   g_emaSlowVal += (2.0 / ((double)InpEmaSlow + 1.0)) * (closes[2] - g_emaSlowVal);
   g_indLastBar = barOpenTime;
   return true;
}

//+//----------------------------------------------------------------+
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

int GetEaPosition(double &avgEntry, datetime &earliestOpen, ulong &posIdent)
{
   double netVol = 0, wPx = 0, absVol = 0;
   avgEntry = 0; earliestOpen = 0; posIdent = 0;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition(ticket)) continue;

      double vol = PositionGetDouble(POSITION_VOLUME);
      double px  = PositionGetDouble(POSITION_PRICE_OPEN);
      datetime ot = (datetime)PositionGetInteger(POSITION_TIME);
      ulong pid  = (ulong)PositionGetInteger(POSITION_IDENTIFIER);
      ENUM_POSITION_TYPE pt = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);

      netVol += (pt == POSITION_TYPE_BUY) ? vol : -vol;
      wPx += px * vol; absVol += vol;
      if(earliestOpen == 0 || ot < earliestOpen) { earliestOpen = ot; posIdent = pid; }
   }
   if(absVol > 0) avgEntry = wPx / absVol;
   return (netVol > 1e-6) ? 1 : ((netVol < -1e-6) ? -1 : 0);
}

bool CloseAllEaPositions(const string reason)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition(ticket)) continue;
      if(!g_trade.PositionClose(ticket))
         PrintFormat("[AuLab SmcSweep] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab SmcSweep] Closed #%I64u (%s)", ticket, reason);
   }
   double ep; datetime eo; ulong pid;
   return (GetEaPosition(ep, eo, pid) == 0);
}

bool OpenDirection(const int dir, const string tag)
{
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
   { PrintFormat("[AuLab SmcSweep] Spread %d > %d, skip %s", SymbolInfoInteger(_Symbol, SYMBOL_SPREAD), InpMaxSpreadPoints, tag); return false; }

   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   MqlTradeRequest req; MqlTradeCheckResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL; req.symbol = _Symbol; req.volume = InpLots; req.type = otype;
   req.price = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   req.magic = InpMagicNumber; req.deviation = InpSlippagePoints; req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   { PrintFormat("[AuLab SmcSweep] OrderCheck blocked: %u (%s)", res.retcode, res.comment); return false; }

   bool sent = (dir > 0) ? g_trade.Buy(InpLots, _Symbol, 0, 0, 0, tag) : g_trade.Sell(InpLots, _Symbol, 0, 0, 0, tag);
   if(!sent)
   { PrintFormat("[AuLab SmcSweep] Order failed: %u (%s)", g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription()); return false; }

   double ep; datetime eo; ulong pid;
   g_lastPosSign    = GetEaPosition(ep, eo, pid);
   g_posIdent       = pid;
   g_entryExactTime = (eo > 0) ? eo : TimeCurrent();
   g_entryBarTime   = BarOpenOf(g_entryExactTime);
   return true;
}

void SyncHardStop(const int dir, const double rawSl)
{
   if(!InpBrokerHardStop || rawSl <= 0) return;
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
      g_trade.PositionModify(t, sl, curTP);
   }
}

double ComputeCurrentStop(const int posSign, const double entryPx, const double atrVal)
{
   double stop = 0.0;
   if(posSign > 0)
   {
      stop = MathMax(g_slPx, g_peak - atrVal * InpTrailAtr);
      if(InpBeAtr > 0 && (g_peak - entryPx) >= atrVal * InpBeAtr)
         stop = MathMax(stop, entryPx);
   }
   else
   {
      stop = MathMin(g_slPx, g_trough + atrVal * InpTrailAtr);
      if(InpBeAtr > 0 && (entryPx - g_trough) >= atrVal * InpBeAtr)
         stop = MathMin(stop, entryPx);
   }
   return stop;
}

//+//----------------------------------------------------------------+
//| Lifecycle: OnInit / OnDeinit / OnTick                            |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpSweepLookback < 2 || InpEmaFast < 2 || InpEmaSlow <= InpEmaFast || InpAtrPeriod < 2 ||
      InpStopAtr <= 0 || InpTrailAtr <= 0 || InpBeAtr < 0 || InpMinGapAtr <= 0 || InpFvgMaxAge < 2 ||
      InpMinFvgScore < 0 || InpMinFvgScore > 100)
   { Alert("[AuLab SmcSweep] 参数无效：EMA慢线必须大于快线，回看根数/ATR须为正，FVG评分须在0-100。"); return INIT_PARAMETERS_INCORRECT; }
   if(!ValidateFixedLots(InpLots))
   { Alert(StringFormat("[AuLab SmcSweep] %s 不支持固定 %.2f 手", _Symbol, InpLots)); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   if(GlobalVariableCheck(GvKey("PosIdent")))  g_posIdent      = (ulong)GlobalVariableGet(GvKey("PosIdent"));
   if(GlobalVariableCheck(GvKey("PendingEx"))) g_pendingExit   = (GlobalVariableGet(GvKey("PendingEx")) > 0.5);
   if(GlobalVariableCheck(GvKey("LastFvgTs"))) g_lastUsedFvgTs = (datetime)GlobalVariableGet(GvKey("LastFvgTs"));
   if(GlobalVariableCheck(GvKey("LastSwDir"))) g_lastSweepDir  = (int)GlobalVariableGet(GvKey("LastSwDir"));
   if(GlobalVariableCheck(GvKey("LastSwTs")))  g_lastSweepTime = (datetime)GlobalVariableGet(GvKey("LastSwTs"));

   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0) UpdateIndicators(g_lastBarTime);

   double ep; datetime eo; ulong pid;
   g_lastPosSign = GetEaPosition(ep, eo, pid);
   if(g_lastPosSign != 0)
   {
      ulong savedPid   = g_posIdent;
      g_posIdent       = pid;
      g_entryExactTime = eo;
      g_entryBarTime   = BarOpenOf(eo);
      g_peak           = ep;
      g_trough         = ep;
      double fallbackAtr = (g_indReady && g_wilderAtr > 0) ? g_wilderAtr : (ep * 0.003);
      g_slPx = (g_lastPosSign > 0) ? (ep - InpStopAtr * fallbackAtr) : (ep + InpStopAtr * fallbackAtr);

      if(savedPid == pid)
      {
         if(GlobalVariableCheck(GvKey("StructSL"))) g_slPx   = GlobalVariableGet(GvKey("StructSL"));
         if(GlobalVariableCheck(GvKey("Peak")))     g_peak   = MathMax(g_peak, GlobalVariableGet(GvKey("Peak")));
         if(GlobalVariableCheck(GvKey("Trough")))   g_trough = MathMin(g_trough, GlobalVariableGet(GvKey("Trough")));
      }
   }

   g_initialized = true;
   SaveState();
   RenderVisuals(g_lastPosSign, ep, true);
   PrintFormat("[AuLab SmcSweep v2.1] Ready %s %s | Mode=%s MinFvgScore=%d KZ=%s | lb=%d EMA(%d/%d) Trail=%.1f | Lots=%.2f Magic=%I64u",
               _Symbol, EnumToString(InpTimeframe), InpUseFvg ? "Sweep+FVG" : "PureSweep",
               InpMinFvgScore, InpUseKillzone ? "ON" : "OFF", InpSweepLookback, InpEmaFast, InpEmaSlow, InpTrailAtr, InpLots, InpMagicNumber);
   return INIT_SUCCEEDED;
}

string FormatCountdown(const datetime curBarOpen)
{
   if(curBarOpen <= 0) return "--:--";
   long rem = (long)(curBarOpen + PeriodSeconds(InpTimeframe)) - (long)TimeCurrent();
   if(rem < 0) rem = 0;
   return StringFormat("%02I64d:%02I64d", rem / 60, rem % 60);
}

string ObjPrefix()
{
   return StringFormat("AuLabSMC_%I64u_", InpMagicNumber);
}

void ClearAllVisuals()
{
   ObjectsDeleteAll(0, ObjPrefix());
   Comment("");
}

double GetFloatingPnl()
{
   double pnl = 0.0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition(ticket)) continue;
      pnl += PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
   }
   return pnl;
}

void UpsertPanelBg(const string name, const int x, const int y, const int w, const int h)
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

void UpsertPanelLabel(const string name, const int x, const int y, const string text, const color clr, const int fontSize = 9, const bool bold = false)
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

void UpsertTrendLine(const string name, const datetime t1, const double p1, const datetime t2, const double p2,
                     const color clr, const ENUM_LINE_STYLE style, const int width, const bool back)
{
   if(ObjectFind(0, name) < 0)
   {
      ObjectCreate(0, name, OBJ_TREND, 0, t1, p1, t2, p2);
      ObjectSetInteger(0, name, OBJPROP_RAY_RIGHT, false);
      ObjectSetInteger(0, name, OBJPROP_RAY_LEFT, false);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   }
   else
   {
      ObjectMove(0, name, 0, t1, p1);
      ObjectMove(0, name, 1, t2, p2);
   }
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetInteger(0, name, OBJPROP_STYLE, style);
   ObjectSetInteger(0, name, OBJPROP_WIDTH, width);
   ObjectSetInteger(0, name, OBJPROP_BACK, back);
}

void UpsertTextTag(const string name, const datetime ts, const double price, const string text, const color clr, const int fontSize = 8)
{
   if(ObjectFind(0, name) < 0)
   {
      ObjectCreate(0, name, OBJ_TEXT, 0, ts, price);
      ObjectSetInteger(0, name, OBJPROP_ANCHOR, ANCHOR_LEFT);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
      ObjectSetString(0, name, OBJPROP_FONT, "Microsoft YaHei");
   }
   else
   {
      ObjectMove(0, name, 0, ts, price);
   }
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, fontSize);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetString(0, name, OBJPROP_TEXT, text);
}

void DrawEmaLines()
{
   string pfx = ObjPrefix();
   ObjectsDeleteAll(0, pfx + "EMA_");
   if(!InpShowChartVisuals || !g_indReady) return;

   int avail = iBars(_Symbol, InpTimeframe);
   int visBars = MathMax(20, MathMin(InpVisualEmaBars, avail - 2));
   int count = MathMin(avail - 1, MathMax(visBars + InpEmaSlow + 20, InpEmaSlow + 50));
   if(count < InpEmaSlow + 2) return;

   datetime times[]; double closes[];
   ArraySetAsSeries(times, false); ArraySetAsSeries(closes, false);
   if(CopyTime(_Symbol, InpTimeframe, 1, count, times) != count ||
      CopyClose(_Symbol, InpTimeframe, 1, count, closes) != count)
      return;

   double emaF[], emaS[];
   ArrayResize(emaF, count); ArrayResize(emaS, count);
   double fSum = 0.0, sSum = 0.0;
   for(int i = 0; i < InpEmaFast; i++) fSum += closes[i];
   emaF[InpEmaFast - 1] = fSum / (double)InpEmaFast;
   double alphaF = 2.0 / ((double)InpEmaFast + 1.0);
   for(int i = InpEmaFast; i < count; i++) emaF[i] = emaF[i - 1] + alphaF * (closes[i] - emaF[i - 1]);

   for(int i = 0; i < InpEmaSlow; i++) sSum += closes[i];
   emaS[InpEmaSlow - 1] = sSum / (double)InpEmaSlow;
   double alphaS = 2.0 / ((double)InpEmaSlow + 1.0);
   for(int i = InpEmaSlow; i < count; i++) emaS[i] = emaS[i - 1] + alphaS * (closes[i] - emaS[i - 1]);

   int startIdx = MathMax(InpEmaSlow, count - visBars);
   for(int i = startIdx + 1; i < count; i++)
   {
      UpsertTrendLine(pfx + StringFormat("EMA_F_%d", i), times[i - 1], emaF[i - 1], times[i], emaF[i],
                      clrDeepSkyBlue, STYLE_SOLID, 2, true);
      UpsertTrendLine(pfx + StringFormat("EMA_S_%d", i), times[i - 1], emaS[i - 1], times[i], emaS[i],
                      clrMediumPurple, STYLE_SOLID, 2, true);
   }
}

void DrawStructureOverlays(const int posSign, const double entryPx, const double swHi, const double swLo, const double stopPx)
{
   string pfx = ObjPrefix();
   if(!InpShowChartVisuals || !g_indReady)
   {
      ObjectsDeleteAll(0, pfx + "SW_");
      ObjectsDeleteAll(0, pfx + "FVG_");
      ObjectsDeleteAll(0, pfx + "SL_");
      return;
   }

   int barSec = MathMax(60, PeriodSeconds(InpTimeframe));
   datetime tEnd = iTime(_Symbol, InpTimeframe, 0) + barSec * 3;
   datetime tStart = iTime(_Symbol, InpTimeframe, InpSweepLookback + 1);
   if(tStart > 0 && swHi > 0 && swLo > 0)
   {
      UpsertTrendLine(pfx + "SW_Hi", tStart, swHi, tEnd, swHi, clrIndianRed, STYLE_DOT, 1, true);
      UpsertTrendLine(pfx + "SW_Lo", tStart, swLo, tEnd, swLo, clrMediumSeaGreen, STYLE_DOT, 1, true);
      UpsertTextTag(pfx + "SW_HiLbl", tEnd, swHi, StringFormat(" 扫荡上沿 %.2f", swHi), clrIndianRed);
      UpsertTextTag(pfx + "SW_LoLbl", tEnd, swLo, StringFormat(" 扫荡下沿 %.2f", swLo), clrMediumSeaGreen);
   }

   // Active FVG boxes + score tags
   ObjectsDeleteAll(0, pfx + "FVG_");
   if(InpUseFvg)
   {
      datetime boxEnd = iTime(_Symbol, InpTimeframe, 0) + barSec * 4;
      for(int i = 0; i < ArraySize(g_fvgs); i++)
      {
         if(g_fvgs[i].used) continue;
         int sh = iBarShift(_Symbol, InpTimeframe, g_fvgs[i].createdTime, false);
         int age = (sh >= 1) ? (sh - 1) : 0;
         double score = g_fvgs[i].staticScore + 20.0 + MathMax(0.0, 1.0 - (double)age / (double)MathMax(1, InpFvgMaxAge)) * 15.0;
         bool pass = (score >= (double)InpMinFvgScore);

         string bName = pfx + StringFormat("FVG_Box_%d", i);
         ObjectCreate(0, bName, OBJ_RECTANGLE, 0, g_fvgs[i].createdTime, g_fvgs[i].top, boxEnd, g_fvgs[i].bot);
         ObjectSetInteger(0, bName, OBJPROP_COLOR, (g_fvgs[i].dir > 0) ? (pass ? C'24,95,60' : C'45,60,55') : (pass ? C'115,38,44' : C'70,48,50'));
         ObjectSetInteger(0, bName, OBJPROP_FILL, true);
         ObjectSetInteger(0, bName, OBJPROP_BACK, true);
         ObjectSetInteger(0, bName, OBJPROP_SELECTABLE, false);
         ObjectSetInteger(0, bName, OBJPROP_HIDDEN, true);

         double mid = 0.5 * (g_fvgs[i].top + g_fvgs[i].bot);
         string lbl = StringFormat(" %s %.0f分%s", g_fvgs[i].dir > 0 ? "FVG多" : "FVG空", score, pass ? "" : "(未达标)");
         UpsertTextTag(pfx + StringFormat("FVG_Lbl_%d", i), boxEnd, mid, lbl,
                       (g_fvgs[i].dir > 0) ? (pass ? clrMediumSeaGreen : clrGray) : (pass ? clrIndianRed : clrGray), 8);
      }
   }

   // Trailing / structural protection line
   if(posSign != 0 && stopPx > 0)
   {
      string slName = pfx + "SL_Line";
      if(ObjectFind(0, slName) < 0)
      {
         ObjectCreate(0, slName, OBJ_HLINE, 0, 0, stopPx);
         ObjectSetInteger(0, slName, OBJPROP_SELECTABLE, false);
         ObjectSetInteger(0, slName, OBJPROP_HIDDEN, true);
      }
      else
         ObjectSetDouble(0, slName, OBJPROP_PRICE, stopPx);
      ObjectSetInteger(0, slName, OBJPROP_COLOR, clrOrange);
      ObjectSetInteger(0, slName, OBJPROP_STYLE, STYLE_DASH);
      ObjectSetInteger(0, slName, OBJPROP_WIDTH, 2);
      UpsertTextTag(pfx + "SL_Lbl", tEnd, stopPx, StringFormat(" 保护止损 %.2f", stopPx), clrOrange, 9);
   }
   else
   {
      ObjectsDeleteAll(0, pfx + "SL_");
   }
}

void RenderVisuals(const int posSign, const double entryPx, const bool fullRedraw)
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;

   string pfx = ObjPrefix();
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   string modeStr = InpUseFvg ? StringFormat("Sweep+FVG(>=%d)", InpMinFvgScore) : "纯流动性扫荡";

   double hiBuf[], loBuf[];
   double swHi = 0.0, swLo = 0.0;
   if(CopyHigh(_Symbol, InpTimeframe, 2, InpSweepLookback, hiBuf) == InpSweepLookback &&
      CopyLow(_Symbol, InpTimeframe, 2, InpSweepLookback, loBuf) == InpSweepLookback)
   { swHi = hiBuf[ArrayMaximum(hiBuf)]; swLo = loBuf[ArrayMinimum(loBuf)]; }

   double stopPx = (posSign != 0 && g_indReady) ? ComputeCurrentStop(posSign, entryPx, g_wilderAtr) : 0.0;
   if(fullRedraw) DrawEmaLines();
   if(fullRedraw || posSign != 0) DrawStructureOverlays(posSign, entryPx, swHi, swLo, stopPx);

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx + "UI_");
      if(!g_indReady)
      {
         Comment(StringFormat("AuLab %s %s (%s) | 预热中 | 现价: %.2f | 倒计时: %s",
                              modeStr, _Symbol, EnumToString(InpTimeframe), bid, cd));
      }
      else
      {
         Comment(StringFormat("AuLab %s %s (%s) | %s | 扫荡[%.2f~%.2f] | 保护:%.2f | ATR:%.2f | 点差:%d | %s",
                              modeStr, _Symbol, EnumToString(InpTimeframe),
                              posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"),
                              swLo, swHi, stopPx, g_wilderAtr, spread, cd));
      }
      ChartRedraw(0);
      return;
   }

   Comment("");
   UpsertPanelBg(pfx + "UI_Bg", 14, 24, 460, 190);
   UpsertPanelLabel(pfx + "UI_Title", 26, 32,
                    StringFormat("AuLab SMC 流动性扫荡  |  %s · %s  |  %s",
                                 _Symbol, EnumToString(InpTimeframe), modeStr),
                    clrWhite, 9, true);

   if(!g_indReady)
   {
      UpsertPanelLabel(pfx + "UI_R1", 26, 56, "状态: 正在预热历史 K 线与指标...", clrGold, 9);
      UpsertPanelLabel(pfx + "UI_R2", 26, 78, StringFormat("持仓: %s  |  现价: %.2f", posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), bid), clrSilver, 9);
      UpsertPanelLabel(pfx + "UI_R3", 26, 100, StringFormat("K线倒计时: %s  |  Magic: %I64u", cd, InpMagicNumber), clrSilver, 9);
      ChartRedraw(0);
      return;
   }

   double close1 = iClose(_Symbol, InpTimeframe, 1);
   int bias = (g_emaFastVal > g_emaSlowVal && close1 > g_emaSlowVal) ? 1 :
              ((g_emaFastVal < g_emaSlowVal && close1 < g_emaSlowVal) ? -1 : 0);
   string biasText = (bias > 0) ? StringFormat("方向偏置: 多头偏置 (EMA%d > EMA%d，只抓做多)", InpEmaFast, InpEmaSlow)
                   : ((bias < 0) ? StringFormat("方向偏置: 空头偏置 (EMA%d < EMA%d，只抓做空)", InpEmaFast, InpEmaSlow)
                                 : "方向偏置: 中性观望 (均线未对齐，暂停新开仓)");
   color biasClr = (bias > 0) ? clrMediumSeaGreen : ((bias < 0) ? clrTomato : clrSilver);
   UpsertPanelLabel(pfx + "UI_R1", 26, 56, biasText, biasClr, 9, true);

   if(posSign != 0)
   {
      double pnl = GetFloatingPnl();
      UpsertPanelLabel(pfx + "UI_R2", 26, 78,
                       StringFormat("持仓: %s %.2f手 @ %.2f  |  浮盈: %+.2f USD",
                                    posSign > 0 ? "多单" : "空单", InpLots, entryPx, pnl),
                       pnl >= 0 ? clrMediumSeaGreen : clrTomato, 9, true);
      UpsertPanelLabel(pfx + "UI_R4", 26, 122,
                       StringFormat("保护止损: %.2f (距现价 %.2f)  |  EMA: %.2f / %.2f",
                                    stopPx, MathAbs(bid - stopPx), g_emaFastVal, g_emaSlowVal),
                       clrOrange, 9);
   }
   else
   {
      UpsertPanelLabel(pfx + "UI_R2", 26, 78,
                       StringFormat("持仓: 空仓待机  |  现价: %.2f (等待扫荡收回/FVG回踩)", bid),
                       clrGainsboro, 9);
      UpsertPanelLabel(pfx + "UI_R4", 26, 122,
                       StringFormat("EMA(%d/%d): %.2f / %.2f  |  初始止损约 %.2f ATR",
                                    InpEmaFast, InpEmaSlow, g_emaFastVal, g_emaSlowVal, InpStopAtr),
                       clrDeepSkyBlue, 9);
   }

   UpsertPanelLabel(pfx + "UI_R3", 26, 100,
                    StringFormat("扫荡触发区(%d): [%.2f ~ %.2f]  |  突破收回即进场",
                                 InpSweepLookback, swLo, swHi),
                    clrLightSteelBlue, 9);

   double bestScore = 0.0;
   int activeFvgCnt = 0;
   datetime curBar0 = iTime(_Symbol, InpTimeframe, 0);
   for(int i = 0; i < ArraySize(g_fvgs); i++)
   {
      if(g_fvgs[i].used) continue;
      activeFvgCnt++;
      int sh = iBarShift(_Symbol, InpTimeframe, g_fvgs[i].createdTime, false);
      int age = (sh >= 1) ? (sh - 1) : 0;
      double sc = g_fvgs[i].staticScore + 20.0 + MathMax(0.0, 1.0 - (double)age / (double)MathMax(1, InpFvgMaxAge)) * 15.0;
      if(sc > bestScore) bestScore = sc;
   }
   string fvgInfo = InpUseFvg
      ? (activeFvgCnt > 0 ? StringFormat("活跃FVG: %d个 (最高 %.0f分)", activeFvgCnt, bestScore) : "活跃FVG: 0个")
      : "FVG融合: 已关闭(纯扫荡)";
   UpsertPanelLabel(pfx + "UI_R5", 26, 144,
                    StringFormat("%s  |  ATR(%d): %.2f", fvgInfo, InpAtrPeriod, g_wilderAtr),
                    clrSilver, 9);

   string kzText = InpUseKillzone ? (InKillzone(curBar0) ? "Killzone交易中" : "Killzone外禁开") : "全天交易";
   UpsertPanelLabel(pfx + "UI_R6", 26, 166,
                    StringFormat("点差: %d/%d  |  K线倒计时: %s  |  %s  |  Magic: %I64u",
                                 spread, InpMaxSpreadPoints, cd, kzText, InpMagicNumber),
                    (InpMaxSpreadPoints > 0 && spread > InpMaxSpreadPoints) ? clrTomato : clrSilver, 9);
   ChartRedraw(0);
}

void OnDeinit(const int reason)
{
   if(g_initialized && reason != REASON_INITFAILED) SaveState();
   ClearAllVisuals();
}

void OnTick()
{
   if(!g_initialized) return;

   if(g_pendingExit)
   {
      if(!CloseAllEaPositions("retry pending exit")) return;
      g_pendingExit = false; g_lastPosSign = 0; g_posIdent = 0; g_slPx = 0; g_peak = 0; g_trough = 0;
      SaveState();
      return;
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
            double ep; datetime eo; ulong pid;
            int curSign = GetEaPosition(ep, eo, pid);
            bool needFull = false;
            if(!g_indReady && g_lastBarTime > 0) needFull = UpdateIndicators(g_lastBarTime);
            RenderVisuals(curSign, ep, needFull);
         }
      }
      return;
   }

   int minWarmup = MathMax(InpSweepLookback + 3, MathMax(InpEmaSlow, InpAtrPeriod) + 3);
   if(iBars(_Symbol, InpTimeframe) < minWarmup) return;

   double openPx  = iOpen(_Symbol, InpTimeframe, 1);
   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
   double closePx = iClose(_Symbol, InpTimeframe, 1);
   if(closePx <= 0 || !UpdateIndicators(barTime)) return;
   double atrVal = g_wilderAtr;

   double entryPx; datetime eo; ulong pid;
   int posSign = GetEaPosition(entryPx, eo, pid);
   if(posSign != g_lastPosSign || (pid != 0 && pid != g_posIdent))
   {
      g_lastPosSign    = posSign;
      g_posIdent       = pid;
      g_entryExactTime = eo;
      g_entryBarTime   = BarOpenOf(eo);
      if(posSign != 0)
      {
         g_peak   = entryPx;
         g_trough = entryPx;
         if(g_slPx <= 0.0)
            g_slPx = (posSign > 0) ? (entryPx - InpStopAtr * atrVal) : (entryPx + InpStopAtr * atrVal);
      }
      else
      {
         g_slPx = 0.0; g_peak = 0.0; g_trough = 0.0;
      }
   }

   bool isPreFill = (g_entryBarTime > 0 && barTime < g_entryBarTime);

   // 1. Manage open position (structural stop + Chandelier trail + optional BE)
   if(posSign != 0 && !isPreFill)
   {
      if(g_entryBarTime == 0 || barTime > g_entryBarTime || (g_entryExactTime - g_entryBarTime <= 2))
      {
         g_peak   = MathMax(g_peak, highPx);
         g_trough = MathMin(g_trough, lowPx);
      }

      double stopPx = ComputeCurrentStop(posSign, entryPx, atrVal);
      if((posSign > 0 && closePx <= stopPx) || (posSign < 0 && closePx >= stopPx))
      {
         if(!CloseAllEaPositions(StringFormat("smc_exit @ %.2f", stopPx))) g_pendingExit = true;
         else { g_lastPosSign = 0; g_posIdent = 0; g_slPx = 0; g_peak = 0; g_trough = 0; }
         g_lastBarTime = barTime;
         SaveState();
         RenderVisuals(g_lastPosSign, 0.0, true);
         return;
      }
      SyncHardStop(posSign, stopPx);
   }

   double hiBuf[], loBuf[];
   double prevHi = 0.0, prevLo = 0.0;
   bool hasRange = (CopyHigh(_Symbol, InpTimeframe, 2, InpSweepLookback, hiBuf) == InpSweepLookback &&
                    CopyLow(_Symbol, InpTimeframe, 2, InpSweepLookback, loBuf) == InpSweepLookback);
   if(hasRange)
   {
      prevHi = hiBuf[ArrayMaximum(hiBuf)];
      prevLo = loBuf[ArrayMinimum(loBuf)];
      if(lowPx < prevLo && closePx > prevLo && closePx > openPx) { g_lastSweepDir = 1; g_lastSweepTime = barTime; }
      else if(highPx > prevHi && closePx < prevHi && closePx < openPx) { g_lastSweepDir = -1; g_lastSweepTime = barTime; }
   }

   // 2. Update FVG boxes even while in position (matching Python state progression)
   if(InpUseFvg && hasRange)
   {
      double o1 = iOpen(_Symbol, InpTimeframe, 3), h1 = iHigh(_Symbol, InpTimeframe, 3), l1 = iLow(_Symbol, InpTimeframe, 3), c1 = iClose(_Symbol, InpTimeframe, 3);
      double o2 = iOpen(_Symbol, InpTimeframe, 2), h2 = iHigh(_Symbol, InpTimeframe, 2), l2 = iLow(_Symbol, InpTimeframe, 2), c2 = iClose(_Symbol, InpTimeframe, 2);
      UpdateFvgList(highPx, lowPx, closePx, barTime, o1, h1, l1, c1, o2, h2, l2, c2, atrVal, prevHi, prevLo);
   }

   g_lastBarTime = barTime;
   if(isPreFill || posSign != 0 || !InKillzone(barTime))
   {
      SaveState();
      RenderVisuals(posSign, entryPx, true);
      return;
   }

   // 3. Evaluate Sweep & 5-factor scored FVG pullback entry when flat
   int bias = (g_emaFastVal > g_emaSlowVal && closePx > g_emaSlowVal) ? 1 :
              ((g_emaFastVal < g_emaSlowVal && closePx < g_emaSlowVal) ? -1 : 0);

   if(bias != 0 && hasRange)
   {
      if(bias == 1 && lowPx < prevLo && closePx > prevLo && closePx > openPx)
      {
         g_slPx = lowPx - InpStopAtr * atrVal;
         g_peak = highPx;
         if(!OpenDirection(1, "AuLab_SmcSweep_L")) { g_slPx = 0.0; g_peak = 0.0; }
         else posSign = 1;
      }
      else if(bias == -1 && highPx > prevHi && closePx < prevHi && closePx < openPx)
      {
         g_slPx = highPx + InpStopAtr * atrVal;
         g_trough = lowPx;
         if(!OpenDirection(-1, "AuLab_SmcSweep_S")) { g_slPx = 0.0; g_trough = 0.0; }
         else posSign = -1;
      }
   }

   if(InpUseFvg && posSign == 0 && bias != 0)
   {
      for(int i = 0; i < ArraySize(g_fvgs); i++)
      {
         if(g_fvgs[i].used || g_fvgs[i].dir != bias) continue;
         int sh = iBarShift(_Symbol, InpTimeframe, g_fvgs[i].createdTime, false);
         int age = (sh >= 1) ? (sh - 1) : 0;
         if(age < 1) continue;

         double trendScore = 20.0;
         double freshScore = MathMax(0.0, 1.0 - (double)age / (double)MathMax(1, InpFvgMaxAge)) * 15.0;
         double totalScore = g_fvgs[i].staticScore + trendScore + freshScore;
         if(totalScore < (double)InpMinFvgScore) continue;

         if(g_fvgs[i].dir == 1 && lowPx <= g_fvgs[i].top && closePx >= g_fvgs[i].bot && closePx > openPx)
         {
            g_slPx = MathMin(g_fvgs[i].bot, lowPx) - InpStopAtr * atrVal;
            g_peak = highPx;
            if(OpenDirection(1, "AuLab_SmcFvg_L"))
            {
               PrintFormat("[AuLab SmcSweep] FVG long score=%.1f", totalScore);
               g_fvgs[i].used = true;
               g_lastUsedFvgTs = g_fvgs[i].createdTime;
               posSign = 1;
            }
            else { g_slPx = 0.0; g_peak = 0.0; }
            break;
         }
         else if(g_fvgs[i].dir == -1 && highPx >= g_fvgs[i].bot && closePx <= g_fvgs[i].top && closePx < openPx)
         {
            g_slPx = MathMax(g_fvgs[i].top, highPx) + InpStopAtr * atrVal;
            g_trough = lowPx;
            if(OpenDirection(-1, "AuLab_SmcFvg_S"))
            {
               PrintFormat("[AuLab SmcSweep] FVG short score=%.1f", totalScore);
               g_fvgs[i].used = true;
               g_lastUsedFvgTs = g_fvgs[i].createdTime;
               posSign = -1;
            }
            else { g_slPx = 0.0; g_trough = 0.0; }
            break;
         }
      }
   }

   double curEp; datetime curEo; ulong curPid;
   int finalSign = GetEaPosition(curEp, curEo, curPid);
   RenderVisuals(finalSign, curEp, true);
   SaveState();
}
//+------------------------------------------------------------------+
