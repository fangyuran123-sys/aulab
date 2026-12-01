//+------------------------------------------------------------------+
//|                                         AuLab_Keltner_XAU_1h.mq5 |
//|           1:1 port of AuLab builtin_keltner_breakout (tuned 1h)  |
//|  Preset: period=20, atr=15, channel=2.75, stop=5.5, reentry=10   |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "Keltner/ATR自适应通道突破 (1h调优主力) - 固定0.04手"

#include <Trade/Trade.mqh>

//--- Input parameters (1:1 AuLab IS/OOS champion preset, Netting单EA模式)
input double          InpLots                  = 0.04;         // 固定下单手数
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input int             InpMaPeriod              = 20;           // 通道中线 SMA 周期
input int             InpAtrPeriod             = 15;           // Wilder ATR 周期
input double          InpChannelMult           = 2.75;         // 通道半宽 ATR 倍数
input double          InpStopMult              = 5.5;          // 吊灯回撤 ATR 倍数
input int             InpReentryBars           = 10;           // 止损后同向突破回看冷却根数
input bool            InpBrokerHardStop        = false;        // false=按K线收盘触发吊灯(与回测一致); true=同步服务器硬止损
input int             InpMaxSpreadPoints       = 80;           // 实盘最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)

//--- Global state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastCommentTs  = 0;
double                  g_lastMidPx      = 0.0;
datetime                g_entryExactTime = 0;
datetime                g_entryBarTime   = 0;
ulong                   g_posIdent       = 0;
double                  g_trailAnchor    = 0.0;        // Close-based peak favorable price (matching AuLab)
int                     g_lastPosSign    = 0;
datetime                g_exitBarLong    = 0;
datetime                g_exitBarShort   = 0;
bool                    g_pendingExit    = false;
int                     g_pendingRevDir  = 0;

// Incremental Backtrader Wilder SMMA ATR & SMA mid line
bool                    g_atrReady       = false;
double                  g_wilderAtr      = 0.0;
datetime                g_atrLastBar     = 0;

//+------------------------------------------------------------------+
//| State persistence (isolated Live vs Strategy Tester)             |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_Keltner_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, suffix);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("PosIdent"),     (double)g_posIdent);
   GlobalVariableSet(GvKey("Anchor"),       g_trailAnchor);
   GlobalVariableSet(GvKey("LastPosSign"),  (double)g_lastPosSign);
   GlobalVariableSet(GvKey("ExitBarLong"),  (double)g_exitBarLong);
   GlobalVariableSet(GvKey("ExitBarShort"), (double)g_exitBarShort);
   GlobalVariableSet(GvKey("PendingExit"),  g_pendingExit ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("PendingRev"),   (double)g_pendingRevDir);
}

//+------------------------------------------------------------------+
//| Symbol / Lot / Account safety checks                             |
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
//| Backtrader Wilder SMMA ATR(period) & SMA(period)                 |
//+------------------------------------------------------------------+
bool UpdateWilderAtr(const datetime barOpenTime, double &atrOut)
{
   if(g_atrReady && barOpenTime <= g_atrLastBar) { atrOut = g_wilderAtr; return true; }

   if(!g_atrReady)
   {
      int avail = iBars(_Symbol, InpTimeframe);
      int count = MathMin(avail - 1, 5000);
      if(count < InpAtrPeriod + 1) return false;

      datetime times[]; double highs[], lows[], closes[];
      ArraySetAsSeries(times, false); ArraySetAsSeries(highs, false);
      ArraySetAsSeries(lows, false);  ArraySetAsSeries(closes, false);
      if(CopyTime(_Symbol, InpTimeframe, 1, count, times) != count ||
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
      g_wilderAtr  = atr;
      g_atrLastBar = times[count - 1];
      g_atrReady   = true;
      atrOut       = g_wilderAtr;
      return true;
   }

   double highs[], lows[], closes[];
   ArraySetAsSeries(highs, false); ArraySetAsSeries(lows, false); ArraySetAsSeries(closes, false);
   if(CopyHigh(_Symbol, InpTimeframe, 1, 2, highs) != 2 ||
      CopyLow(_Symbol, InpTimeframe, 1, 2, lows) != 2 ||
      CopyClose(_Symbol, InpTimeframe, 1, 2, closes) != 2)
      return false;

   double tr = MathMax(highs[1] - lows[1], MathMax(MathAbs(highs[1] - closes[0]), MathAbs(lows[1] - closes[0])));
   g_wilderAtr  = ((InpAtrPeriod - 1.0) * g_wilderAtr + tr) / (double)InpAtrPeriod;
   g_atrLastBar = barOpenTime;
   atrOut       = g_wilderAtr;
   return true;
}

bool CalcSmaClose(const int period, double &smaOut)
{
   double buf[];
   ArraySetAsSeries(buf, false);
   if(CopyClose(_Symbol, InpTimeframe, 1, period, buf) != period) return false;
   double s = 0.0;
   for(int i = 0; i < period; i++) s += buf[i];
   smaOut = s / (double)period;
   return true;
}

//+------------------------------------------------------------------+
//| Position helpers, close, preflight & hard stop sync              |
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
         PrintFormat("[AuLab Keltner] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab Keltner] Closed #%I64u (%s)", ticket, reason);
   }
   double ep; datetime eo; ulong pid;
   return (GetEaPosition(ep, eo, pid) == 0);
}

bool ValidateAndCheckOrder(const ENUM_ORDER_TYPE otype, const int dir, const double rawSl, double &validSl, const string tag)
{
   validSl = 0.0;
   if(InpBrokerHardStop)
   {
      if(rawSl <= 0.0) return false;
      double tick = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
      int digits = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
      double sl = (tick > 0) ? NormalizeDouble(MathRound(rawSl / tick) * tick, digits) : NormalizeDouble(rawSl, digits);
      double minDist = MathMax((double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * SymbolInfoDouble(_Symbol, SYMBOL_POINT),
                               SymbolInfoDouble(_Symbol, SYMBOL_POINT));
      double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID), ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
      if((dir > 0 && sl >= bid - minDist) || (dir < 0 && sl <= ask + minDist)) return false;
      validSl = sl;
   }

   MqlTradeRequest req; MqlTradeCheckResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL; req.symbol = _Symbol; req.volume = InpLots; req.type = otype;
   req.price = (otype == ORDER_TYPE_BUY) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   req.sl = validSl; req.deviation = InpSlippagePoints;
   req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   {
      PrintFormat("[AuLab Keltner] OrderCheck blocked: %u (%s)", res.retcode, res.comment);
      return false;
   }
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
      if(g_trade.PositionModify(t, sl, curTP))
      {
         uint rc = g_trade.ResultRetcode();
         if(rc != TRADE_RETCODE_DONE && rc != TRADE_RETCODE_NO_CHANGES)
            PrintFormat("[AuLab Keltner] SL modify rejected #%I64u: %u", t, rc);
      }
   }
}

bool OpenDirection(const int dir, const string tag)
{
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
   { g_pendingRevDir = 0; return false; }

   double ep; datetime eo; ulong pid;
   int curPos = GetEaPosition(ep, eo, pid);
   if(curPos != 0 && curPos != dir)
   {
      if(!CloseAllEaPositions("reverse signal"))
      {
         g_pendingExit   = true;
         g_pendingRevDir = dir;
         return false;
      }
      g_lastPosSign = 0; g_trailAnchor = 0; g_posIdent = 0;
   }

   double sl = 0, rawSl = (dir > 0) ? (SymbolInfoDouble(_Symbol, SYMBOL_ASK) - g_wilderAtr * InpStopMult)
                                    : (SymbolInfoDouble(_Symbol, SYMBOL_BID) + g_wilderAtr * InpStopMult);
   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   if(!ValidateAndCheckOrder(otype, dir, rawSl, sl, tag)) { g_pendingRevDir = 0; return false; }

   bool sent = (dir > 0) ? g_trade.Buy(InpLots, _Symbol, 0, sl, 0, tag) : g_trade.Sell(InpLots, _Symbol, 0, sl, 0, tag);
   g_pendingRevDir = 0;
   if(sent && (g_trade.ResultRetcode() == TRADE_RETCODE_DONE || g_trade.ResultRetcode() == TRADE_RETCODE_DONE_PARTIAL || g_trade.ResultRetcode() == TRADE_RETCODE_PLACED))
   {
      g_lastPosSign    = GetEaPosition(ep, eo, g_posIdent);
      g_trailAnchor    = (ep > 0) ? ep : g_trade.ResultPrice();
      g_entryExactTime = (eo > 0) ? eo : TimeCurrent();
      g_entryBarTime   = BarOpenOf(g_entryExactTime);
      return true;
   }
   return false;
}

bool PassesReentryFilter(const int dir, const double closePx)
{
   if(InpReentryBars <= 0) return true;
   datetime exitTime = (dir > 0) ? g_exitBarLong : g_exitBarShort;
   if(exitTime <= 0) return true;

   int sh = iBarShift(_Symbol, InpTimeframe, exitTime, false);
   if(sh < 0) return true;
   int barsElapsed = sh - 1; // closed signal bar sits at shift 1
   if(barsElapsed > InpReentryBars) return true;

   // Mirror BaseGoldStrategy.trade_chandelier_signal: len(data) > reentry_bars and close breaks ago=-1 highs/lows
   if(iBars(_Symbol, InpTimeframe) - 1 <= InpReentryBars) return false;

   double buf[];
   ArraySetAsSeries(buf, false);
   if(dir > 0)
   {
      if(CopyHigh(_Symbol, InpTimeframe, 2, InpReentryBars, buf) != InpReentryBars) return false;
      return (closePx > buf[ArrayMaximum(buf)]);
   }
   if(CopyLow(_Symbol, InpTimeframe, 2, InpReentryBars, buf) != InpReentryBars) return false;
   return (closePx < buf[ArrayMinimum(buf)]);
}

//+------------------------------------------------------------------+
//| Lifecycle: OnInit / OnDeinit / OnTick                            |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpMaPeriod < 2 || InpAtrPeriod < 2 || InpChannelMult <= 0 || InpStopMult <= 0 || InpReentryBars < 0)
   { Alert("[AuLab Keltner] 参数无效：周期与通道/止损倍数必须为正数。"); return INIT_PARAMETERS_INCORRECT; }
   if(!ValidateFixedLots(InpLots))
   { Alert(StringFormat("[AuLab Keltner] %s 不支持固定 %.2f 手", _Symbol, InpLots)); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   if(GlobalVariableCheck(GvKey("ExitBarLong")))  g_exitBarLong  = (datetime)GlobalVariableGet(GvKey("ExitBarLong"));
   if(GlobalVariableCheck(GvKey("ExitBarShort"))) g_exitBarShort = (datetime)GlobalVariableGet(GvKey("ExitBarShort"));
   if(GlobalVariableCheck(GvKey("PendingExit")))  g_pendingExit  = (GlobalVariableGet(GvKey("PendingExit")) > 0.5);
   if(GlobalVariableCheck(GvKey("PendingRev")))   g_pendingRevDir = (int)GlobalVariableGet(GvKey("PendingRev"));
   if(GlobalVariableCheck(GvKey("PosIdent")))     g_posIdent     = (ulong)GlobalVariableGet(GvKey("PosIdent"));

   double ep; datetime eo; ulong pid;
   g_lastPosSign = GetEaPosition(ep, eo, pid);
   if(g_lastPosSign != 0)
   {
      ulong savedPid   = g_posIdent;
      g_posIdent       = pid;
      g_entryExactTime = eo;
      g_entryBarTime   = BarOpenOf(eo);
      g_trailAnchor    = ep;
      if(savedPid == pid && GlobalVariableCheck(GvKey("Anchor")))
      {
         double savedA = GlobalVariableGet(GvKey("Anchor"));
         g_trailAnchor = (g_lastPosSign > 0) ? MathMax(g_trailAnchor, savedA) : MathMin(g_trailAnchor, savedA);
      }
   }

   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0)
   {
      double atrTmp = 0.0;
      UpdateWilderAtr(g_lastBarTime, atrTmp);
      CalcSmaClose(InpMaPeriod, g_lastMidPx);
   }
   g_initialized = true;
   SaveState();
   RenderStatusComment(g_lastPosSign);
   PrintFormat("[AuLab Keltner v1.0] Ready %s %s | SMA(%d) ATR(%d) | Ch=%.2f Stop=%.2f Reentry=%d | Lots=%.2f (Netting单EA)",
               _Symbol, EnumToString(InpTimeframe), InpMaPeriod, InpAtrPeriod, InpChannelMult, InpStopMult, InpReentryBars, InpLots);
   return INIT_SUCCEEDED;
}

string FormatCountdown(const datetime curBarOpen)
{
   if(curBarOpen <= 0) return "--:--";
   long rem = (long)(curBarOpen + PeriodSeconds(InpTimeframe)) - (long)TimeCurrent();
   if(rem < 0) rem = 0;
   return StringFormat("%02I64d:%02I64d", rem / 60, rem % 60);
}

void RenderStatusComment(const int posSign)
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);

   if(!g_atrReady || g_lastMidPx <= 0.0)
   {
      Comment(StringFormat("AuLab Keltner %s (%s) | 运行中 (等待/预热K线)\n持仓: %s | 现价: %.2f | 点差: %d | 距收盘: %s",
                           _Symbol, EnumToString(InpTimeframe), posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), bid, spread, cd));
      return;
   }

   double halfW = g_wilderAtr * InpChannelMult;
   if(posSign != 0)
   {
      double stopPx = (posSign > 0) ? (g_trailAnchor - g_wilderAtr * InpStopMult) : (g_trailAnchor + g_wilderAtr * InpStopMult);
      Comment(StringFormat("AuLab Keltner %s (%s) | 运行中\n持仓: %s %.2f | 吊灯线: %.2f | 现价: %.2f\n通道: [%.2f ~ %.2f] | ATR: %.2f | 点差: %d/%d | 距收盘: %s",
                           _Symbol, EnumToString(InpTimeframe), posSign > 0 ? "多单" : "空单", InpLots, stopPx, bid,
                           g_lastMidPx - halfW, g_lastMidPx + halfW, g_wilderAtr, spread, InpMaxSpreadPoints, cd));
      return;
   }

   Comment(StringFormat("AuLab Keltner %s (%s) | 运行中\n持仓: 空仓 | 通道: [%.2f ~ %.2f] | 现价: %.2f\nATR: %.2f | 点差: %d/%d | 距下根收盘: %s",
                        _Symbol, EnumToString(InpTimeframe), g_lastMidPx - halfW, g_lastMidPx + halfW, bid,
                        g_wilderAtr, spread, InpMaxSpreadPoints, cd));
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
      g_pendingExit = false; g_lastPosSign = 0; g_trailAnchor = 0; g_posIdent = 0;
      if(g_pendingRevDir != 0 && g_atrReady)
         OpenDirection(g_pendingRevDir, g_pendingRevDir > 0 ? "AuLab_Keltner_Long" : "AuLab_Keltner_Short");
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
            if(!g_atrReady && g_lastBarTime > 0) { double tmp = 0.0; UpdateWilderAtr(g_lastBarTime, tmp); }
            if(g_lastMidPx <= 0.0) CalcSmaClose(InpMaPeriod, g_lastMidPx);
            RenderStatusComment(curSign);
         }
      }
      return;
   }

   int minWarmup = MathMax(InpMaPeriod, InpAtrPeriod + 1) + 1;
   if(iBars(_Symbol, InpTimeframe) < minWarmup) return;

   double closePx = iClose(_Symbol, InpTimeframe, 1);
   double atrVal = 0.0, midPx = 0.0;
   if(closePx <= 0 || !UpdateWilderAtr(barTime, atrVal) || !CalcSmaClose(InpMaPeriod, midPx))
      return;
   g_lastMidPx = midPx;

   double entryPx; datetime eo; ulong pid;
   int posSign = GetEaPosition(entryPx, eo, pid);
   if(posSign != g_lastPosSign || (pid != 0 && pid != g_posIdent))
   {
      g_lastPosSign    = posSign;
      g_posIdent       = pid;
      g_trailAnchor    = (posSign != 0) ? entryPx : 0.0;
      g_entryExactTime = eo;
      g_entryBarTime   = BarOpenOf(eo);
   }

   bool isPreFill = (g_entryBarTime > 0 && barTime < g_entryBarTime);
   double halfW = atrVal * InpChannelMult;
   double upper = midPx + halfW;
   double lower = midPx - halfW;
   double stopDist = atrVal * InpStopMult;

   // 1. Close-based Chandelier exit (1:1 BaseGoldStrategy.trade_chandelier_signal)
   if(posSign != 0 && !isPreFill)
   {
      if(g_trailAnchor <= 0) g_trailAnchor = entryPx;
      if(g_entryBarTime == 0 || barTime > g_entryBarTime || (g_entryExactTime - g_entryBarTime <= 2))
         g_trailAnchor = (posSign > 0) ? MathMax(g_trailAnchor, closePx) : MathMin(g_trailAnchor, closePx);

      double retreat = (posSign > 0) ? (g_trailAnchor - closePx) : (closePx - g_trailAnchor);
      double stopPx  = (posSign > 0) ? (g_trailAnchor - stopDist) : (g_trailAnchor + stopDist);

      if(retreat > 0 && retreat >= stopDist)
      {
         if(posSign > 0) g_exitBarLong  = barTime;
         else            g_exitBarShort = barTime;
         if(!CloseAllEaPositions(StringFormat("chandelier_stop @ %.2f", stopPx))) g_pendingExit = true;
         else { g_lastPosSign = 0; g_trailAnchor = 0; g_posIdent = 0; }
         g_lastBarTime = barTime;
         SaveState();
         return;
      }

      SyncHardStop(posSign, stopPx);
      Comment(StringFormat("AuLab Keltner %s | %s %.2f | 吊灯线 %.2f | 通道 [%.2f, %.2f]",
                           _Symbol, posSign > 0 ? "多单" : "空单", InpLots, stopPx, lower, upper));
   }

   if(isPreFill) { g_lastBarTime = barTime; SaveState(); return; }

   // 2. Breakout signal & re-entry filter
   int dir = 0;
   if(closePx > upper) dir = 1;
   else if(closePx < lower) dir = -1;

   g_lastBarTime = barTime;
   if(posSign == 0)
   {
      Comment(StringFormat("AuLab Keltner %s | 空仓 | 收盘 %.2f | 通道 [%.2f, %.2f] | ATR %.2f",
                           _Symbol, closePx, lower, upper, atrVal));
   }

   if(dir != 0 && dir * posSign <= 0 && PassesReentryFilter(dir, closePx))
      OpenDirection(dir, dir > 0 ? "AuLab_Keltner_Long" : "AuLab_Keltner_Short");

   SaveState();
}
//+------------------------------------------------------------------+
