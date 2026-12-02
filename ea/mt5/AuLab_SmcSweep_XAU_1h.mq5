//+------------------------------------------------------------------+
//|                                       AuLab_SmcSweep_XAU_1h.mq5  |
//|   1:1 port of AuLab builtin_smc_sweep (IS/OOS + Multi-Start #1)  |
//|  Default: Sweep+FVG Champion (fvg=true, lb=10, EMA 15/50, tr=3.5)|
//|  Alt:     Pure Sweep Champion (fvg=false, lb=15, EMA 30/100, 5.5)|
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "SMC 流动性扫荡 + FVG 融合 (1h寻优多起点100%冠军) - 固定0.04手"

#include <Trade/Trade.mqh>

//--- Input parameters (Default = 🥇 Sweep+FVG Champion; switch comments for 🥈 Pure Sweep)
input double          InpLots                  = 0.04;         // 固定下单手数
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input int             InpSweepLookback         = 10;           // 扫荡回看根数 (纯扫荡版改 15)
input int             InpEmaFast               = 15;           // 顺势快线 EMA (纯扫荡版改 30)
input int             InpEmaSlow               = 50;           // 顺势慢线 EMA (纯扫荡版改 100)
input bool            InpUseFvg                = true;         // 启用 FVG 融合 (true=融合冠军, false=纯扫荡冠军)
input double          InpMinGapAtr             = 0.25;         // FVG 最小缺口 ATR 倍数
input int             InpFvgMaxAge             = 24;           // FVG 有效寿命 (K线根数)
input double          InpStopAtr               = 2.0;          // 初始结构止损 ATR 倍数
input double          InpBeAtr                 = 0.0;          // 保本触发 ATR 倍数 (0=禁用)
input double          InpTrailAtr              = 3.5;          // 吊灯追踪止损 ATR 倍数 (纯扫荡版改 5.5)
input int             InpAtrPeriod             = 14;           // Wilder ATR 周期
input bool            InpBrokerHardStop        = false;        // false=按K线收盘触发止损(与回测一致); true=同步服务器硬止损
input int             InpMaxSpreadPoints       = 80;           // 实盘最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)

struct FvgZone
{
   int      dir;
   double   top;
   double   bot;
   datetime createdTime;
   bool     used;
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

// Incremental indicators (Wilder SMMA ATR + Backtrader EMA)
bool                    g_indReady       = false;
double                  g_wilderAtr      = 0.0;
double                  g_emaFastVal     = 0.0;
double                  g_emaSlowVal     = 0.0;
datetime                g_indLastBar     = 0;
FvgZone                 g_fvgs[];

//+//----------------------------------------------------------------+
//| State persistence (isolated Live vs Strategy Tester)             |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_SmcSweep_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, suffix);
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
//| Indicators (1:1 Backtrader Wilder ATR + EMA + FVG state replay)  |
//+------------------------------------------------------------------+
bool UpdateIndicators(const datetime barOpenTime)
{
   if(g_indReady && barOpenTime <= g_indLastBar) return true;

   if(!g_indReady)
   {
      int avail = iBars(_Symbol, InpTimeframe);
      int count = MathMin(avail - 1, 5000);
      int need = MathMax(InpAtrPeriod + 2, MathMax(InpEmaFast, InpEmaSlow) + 2);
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

      // 1. Backtrader Wilder SMMA ATR
      double trSum = 0.0;
      for(int i = 1; i <= InpAtrPeriod; i++)
         trSum += MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
      double atr = trSum / (double)InpAtrPeriod;
      for(int i = InpAtrPeriod + 1; i < count; i++)
      {
         double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
         atr = ((InpAtrPeriod - 1.0) * atr + tr) / (double)InpAtrPeriod;
      }

      // 2. Standard EMA (SMA seed -> exponential smoothing)
      double emaF = 0.0, emaS = 0.0;
      for(int i = 0; i < InpEmaFast; i++) emaF += closes[i];
      emaF /= (double)InpEmaFast;
      double alphaF = 2.0 / ((double)InpEmaFast + 1.0);
      for(int i = InpEmaFast; i < count; i++) emaF += alphaF * (closes[i] - emaF);

      for(int i = 0; i < InpEmaSlow; i++) emaS += closes[i];
      emaS /= (double)InpEmaSlow;
      double alphaS = 2.0 / ((double)InpEmaSlow + 1.0);
      for(int i = InpEmaSlow; i < count; i++) emaS += alphaS * (closes[i] - emaS);

      // 3. Replay recent FVG zones across last InpFvgMaxAge closed bars
      ArrayResize(g_fvgs, 0);
      if(InpUseFvg)
      {
         int replayStart = MathMax(MathMax(InpAtrPeriod + 1, 2), count - InpFvgMaxAge - 2);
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
            UpdateFvgList(highs[i], lows[i], closes[i], times[i], highs[i - 2], lows[i - 2], opens[i - 1], closes[i - 1], rAtr, i);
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

void UpdateFvgList(const double high, const double low, const double close, const datetime barTs,
                   const double h1, const double l1, const double o2, const double c2,
                   const double atrVal, const int ageRefOffset = -1)
{
   double minGap = atrVal * InpMinGapAtr;
   if(low > h1 && (low - h1) >= minGap && c2 > o2)
   {
      int sz = ArraySize(g_fvgs);
      ArrayResize(g_fvgs, sz + 1);
      g_fvgs[sz].dir = 1; g_fvgs[sz].top = low; g_fvgs[sz].bot = h1;
      g_fvgs[sz].createdTime = barTs;
      g_fvgs[sz].used = (barTs <= g_lastUsedFvgTs);
   }
   else if(high < l1 && (l1 - high) >= minGap && c2 < o2)
   {
      int sz = ArraySize(g_fvgs);
      ArrayResize(g_fvgs, sz + 1);
      g_fvgs[sz].dir = -1; g_fvgs[sz].top = l1; g_fvgs[sz].bot = high;
      g_fvgs[sz].createdTime = barTs;
      g_fvgs[sz].used = (barTs <= g_lastUsedFvgTs);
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

//+//----------------------------------------------------------------+
//| Position helpers, close, preflight & broker hard stop sync       |
//+------------------------------------------------------------------+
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
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;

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
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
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
   req.deviation = InpSlippagePoints; req.comment = tag; req.type_filling = g_fillingMode;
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
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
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
      InpStopAtr <= 0 || InpTrailAtr <= 0 || InpBeAtr < 0 || InpMinGapAtr <= 0 || InpFvgMaxAge < 2)
   { Alert("[AuLab SmcSweep] 参数无效：EMA慢线必须大于快线，回看根数与ATR倍数必须为正。"); return INIT_PARAMETERS_INCORRECT; }
   if(!ValidateFixedLots(InpLots))
   { Alert(StringFormat("[AuLab SmcSweep] %s 不支持固定 %.2f 手", _Symbol, InpLots)); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   if(GlobalVariableCheck(GvKey("PosIdent")))  g_posIdent      = (ulong)GlobalVariableGet(GvKey("PosIdent"));
   if(GlobalVariableCheck(GvKey("PendingEx"))) g_pendingExit   = (GlobalVariableGet(GvKey("PendingEx")) > 0.5);
   if(GlobalVariableCheck(GvKey("LastFvgTs"))) g_lastUsedFvgTs = (datetime)GlobalVariableGet(GvKey("LastFvgTs"));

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
   RenderStatusComment(g_lastPosSign, ep);
   PrintFormat("[AuLab SmcSweep v1.0] Ready %s %s | Mode=%s | lb=%d EMA(%d/%d) Stop=%.1f Trail=%.1f | Lots=%.2f",
               _Symbol, EnumToString(InpTimeframe), InpUseFvg ? "Sweep+FVG" : "PureSweep",
               InpSweepLookback, InpEmaFast, InpEmaSlow, InpStopAtr, InpTrailAtr, InpLots);
   return INIT_SUCCEEDED;
}

string FormatCountdown(const datetime curBarOpen)
{
   if(curBarOpen <= 0) return "--:--";
   long rem = (long)(curBarOpen + PeriodSeconds(InpTimeframe)) - (long)TimeCurrent();
   if(rem < 0) rem = 0;
   return StringFormat("%02I64d:%02I64d", rem / 60, rem % 60);
}

void RenderStatusComment(const int posSign, const double entryPx)
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   string modeStr = InpUseFvg ? "Sweep+FVG融合" : "纯流动性扫荡";

   if(!g_indReady)
   {
      Comment(StringFormat("AuLab %s %s (%s) | 运行中 (预热K线)\n持仓: %s | 现价: %.2f | 点差: %d | 距收盘: %s",
                           modeStr, _Symbol, EnumToString(InpTimeframe),
                           posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), bid, spread, cd));
      return;
   }

   double close1 = iClose(_Symbol, InpTimeframe, 1);
   int bias = (g_emaFastVal > g_emaSlowVal && close1 > g_emaSlowVal) ? 1 :
              ((g_emaFastVal < g_emaSlowVal && close1 < g_emaSlowVal) ? -1 : 0);
   string biasStr = (bias > 0) ? "多头偏置" : ((bias < 0) ? "空头偏置" : "中性观望");

   double hiBuf[], loBuf[];
   double swHi = 0.0, swLo = 0.0;
   if(CopyHigh(_Symbol, InpTimeframe, 2, InpSweepLookback, hiBuf) == InpSweepLookback &&
      CopyLow(_Symbol, InpTimeframe, 2, InpSweepLookback, loBuf) == InpSweepLookback)
   { swHi = hiBuf[ArrayMaximum(hiBuf)]; swLo = loBuf[ArrayMinimum(loBuf)]; }

   if(posSign != 0)
   {
      double stopPx = ComputeCurrentStop(posSign, entryPx, g_wilderAtr);
      Comment(StringFormat("AuLab %s %s (%s) | 运行中\n持仓: %s %.2f @ %.2f | 现价: %.2f\n保护线: %.2f | %s EMA(%d/%d) | 扫荡区: [%.2f ~ %.2f]\nATR: %.2f | FVG活跃: %d | 点差: %d/%d | 距收盘: %s",
                           modeStr, _Symbol, EnumToString(InpTimeframe),
                           posSign > 0 ? "多单" : "空单", InpLots, entryPx, bid,
                           stopPx, biasStr, InpEmaFast, InpEmaSlow, swLo, swHi,
                           g_wilderAtr, ArraySize(g_fvgs), spread, InpMaxSpreadPoints, cd));
      return;
   }

   Comment(StringFormat("AuLab %s %s (%s) | 运行中\n持仓: 空仓 | %s EMA(%d/%d): %.2f / %.2f\n扫荡区(%d): [%.2f ~ %.2f] | 现价: %.2f\nATR: %.2f | FVG活跃: %d | 点差: %d/%d | 距收盘: %s",
                        modeStr, _Symbol, EnumToString(InpTimeframe), biasStr, InpEmaFast, InpEmaSlow, g_emaFastVal, g_emaSlowVal,
                        InpSweepLookback, swLo, swHi, bid, g_wilderAtr, ArraySize(g_fvgs), spread, InpMaxSpreadPoints, cd));
}

void OnDeinit(const int reason)
{
   if(g_initialized && reason != REASON_INITFAILED) SaveState();
   Comment("");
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
            if(!g_indReady && g_lastBarTime > 0) UpdateIndicators(g_lastBarTime);
            RenderStatusComment(curSign, ep);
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
         RenderStatusComment(g_lastPosSign, 0.0);
         return;
      }
      SyncHardStop(posSign, stopPx);
   }

   // 2. Update FVG boxes even while in position (matching Python state progression)
   if(InpUseFvg)
   {
      double h1 = iHigh(_Symbol, InpTimeframe, 3);
      double l1 = iLow(_Symbol, InpTimeframe, 3);
      double o2 = iOpen(_Symbol, InpTimeframe, 2);
      double c2 = iClose(_Symbol, InpTimeframe, 2);
      UpdateFvgList(highPx, lowPx, closePx, barTime, h1, l1, o2, c2, atrVal);
   }

   g_lastBarTime = barTime;
   if(isPreFill || posSign != 0)
   {
      SaveState();
      RenderStatusComment(posSign, entryPx);
      return;
   }

   // 3. Evaluate Sweep & FVG pullback entry when flat
   int bias = (g_emaFastVal > g_emaSlowVal && closePx > g_emaSlowVal) ? 1 :
              ((g_emaFastVal < g_emaSlowVal && closePx < g_emaSlowVal) ? -1 : 0);

   if(bias != 0)
   {
      double hiBuf[], loBuf[];
      if(CopyHigh(_Symbol, InpTimeframe, 2, InpSweepLookback, hiBuf) == InpSweepLookback &&
         CopyLow(_Symbol, InpTimeframe, 2, InpSweepLookback, loBuf) == InpSweepLookback)
      {
         double prevHi = hiBuf[ArrayMaximum(hiBuf)];
         double prevLo = loBuf[ArrayMinimum(loBuf)];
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
   }

   if(InpUseFvg && posSign == 0 && bias != 0)
   {
      for(int i = 0; i < ArraySize(g_fvgs); i++)
      {
         if(g_fvgs[i].used || g_fvgs[i].dir != bias) continue;
         int sh = iBarShift(_Symbol, InpTimeframe, g_fvgs[i].createdTime, false);
         int age = (sh >= 1) ? (sh - 1) : 0;
         if(age < 1) continue;

         if(g_fvgs[i].dir == 1 && lowPx <= g_fvgs[i].top && closePx >= g_fvgs[i].bot && closePx > openPx)
         {
            g_slPx = MathMin(g_fvgs[i].bot, lowPx) - InpStopAtr * atrVal;
            g_peak = highPx;
            if(OpenDirection(1, "AuLab_SmcFvg_L"))
            {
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
   RenderStatusComment(finalSign, curEp);
   SaveState();
}
//+------------------------------------------------------------------+
