//+------------------------------------------------------------------+
//|                               AuLab_IntradayBreakout_XAU_15m.mq5 |
//|     1:1 port of AuLab builtin_intraday_breakout_atr (15m preset) |
//|           Preset: lookback=12, max_trades_per_day=1, atr_stop=2.5 |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "2.10"
#property description "日内突破通道 · 每日1次(稳健冠军+宽保本) - 清爽实盘版 (固定0.04手)"

#include <Trade/Trade.mqh>

//--- Input parameters (1:1 AuLab champion + BE=2.0/+1.0 spread buffer, Netting单EA模式)
input double          InpLots                  = 0.04;         // 固定下单手数
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_M15;   // 策略周期 (默认 M15)
input int             InpLookback              = 12;           // 突破回看根数
input int             InpMaxTradesPerDay       = 1;            // 每个交易日最多开仓次数
input int             InpAtrPeriod             = 14;           // Wilder ATR 周期
input double          InpAtrStopMult           = 2.5;          // ATR 止损倍数
input double          InpBreakevenAtr          = 2.0;          // 保本触发 ATR 倍数 (0=禁用)
input double          InpBreakevenOffset       = 1.0;          // 保本点差缓冲(价差, 0=严格成本价)
input double          InpTrailAtr              = 0.0;          // 移动回撤 ATR 倍数 (0=禁用)
input bool            InpEnableSessionClose    = true;         // 美东17:00日切收盘前强平不过夜
input int             InpBrokerBaseUtcOffset   = 2;            // 券商冬季UTC偏移 (主流MT5填+2; 纯UTC填0)
input bool            InpBrokerFollowsUsDst    = true;         // 券商夏令时是否随美东同步+1h
input int             InpCloseBeforeMin        = 15;           // 美东17:00前多少分钟开始强平
input bool            InpBrokerHardStop        = false;        // false=按K线收盘价止损(与回测一致); true=同步服务器硬止损
input ulong           InpMagicNumber           = 0;            // EA Magic号 (0=Netting单EA管理全仓; >0按Magic隔离)
input int             InpMaxSpreadPoints       = 80;           // 实盘最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示图表暗色状态面板 (false=简洁文字)

//--- Global state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastCommentTs  = 0;
datetime                g_entryExactTime = 0;
datetime                g_entryBarTime   = 0;
ulong                   g_posIdent       = 0;
long                    g_curTradeDay    = -1;
int                     g_tradesToday    = 0;
bool                    g_historyReady   = true;
double                  g_trailAnchor    = 0.0;
int                     g_lastPosSign    = 0;
bool                    g_pendingExit    = false;

// Incremental Backtrader Wilder ATR
bool                    g_atrReady       = false;
double                  g_wilderAtr      = 0.0;
datetime                g_atrLastBar     = 0;

//+------------------------------------------------------------------+
//| State persistence (isolated Live vs Strategy Tester)             |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_Breakout_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("TradeDay"),    (double)g_curTradeDay);
   GlobalVariableSet(GvKey("TradesToday"), (double)g_tradesToday);
   GlobalVariableSet(GvKey("PosIdent"),    (double)g_posIdent);
   GlobalVariableSet(GvKey("Anchor"),      g_trailAnchor);
   GlobalVariableSet(GvKey("LastPosSign"), (double)g_lastPosSign);
   GlobalVariableSet(GvKey("PendingExit"), g_pendingExit ? 1.0 : 0.0);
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
//| America/New_York 17:00 rollover & weekend shift (1:1 AuLab)      |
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

datetime BrokerToNewYorkTime(const datetime brokerTs)
{
   int off = InpBrokerBaseUtcOffset;
   if(InpBrokerFollowsUsDst && IsUsDstUtc(brokerTs - InpBrokerBaseUtcOffset * 3600))
      off += 1;
   datetime utcTs = brokerTs - off * 3600;
   return utcTs + (IsUsDstUtc(utcTs) ? -4 : -5) * 3600;
}

long CalcTradingDayId(const datetime closedBarBroker)
{
   datetime nyTs = BrokerToNewYorkTime(closedBarBroker);
   MqlDateTime ny; TimeToStruct(nyTs, ny);
   int nySec = ny.hour * 3600 + ny.min * 60 + ny.sec;
   datetime tdTs = nyTs - nySec + ((nySec >= 17 * 3600) ? 86400 : 0);

   MqlDateTime td; TimeToStruct(tdTs, td);
   if(td.day_of_week == 6) tdTs += 2 * 86400;      // Saturday -> Monday
   else if(td.day_of_week == 0) tdTs += 1 * 86400; // Sunday -> Monday
   return (long)(tdTs / 86400);
}

bool IsSessionCloseBar(const datetime closedBarBroker)
{
   if(!InpEnableSessionClose) return false;
   datetime nyTs = BrokerToNewYorkTime(closedBarBroker);
   MqlDateTime ny; TimeToStruct(nyTs, ny);

   int barMin   = MathMax(1, PeriodSeconds(InpTimeframe) / 60);
   int nySec    = ny.hour * 3600 + ny.min * 60 + ny.sec;
   int deltaSec = 17 * 3600 - (nySec + barMin * 60);
   int leadSec  = MathMax(InpCloseBeforeMin, barMin) * 60;
   return ((deltaSec >= 0 && deltaSec <= leadSec) || nySec == 17 * 3600);
}

//+------------------------------------------------------------------+
//| Backtrader Wilder SMMA ATR(period)                               |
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

//+------------------------------------------------------------------+
//| Helpers: positions, history count, close & broker hard stop      |
//+------------------------------------------------------------------+
datetime BarOpenOf(const datetime ts)
{
   if(ts <= 0) return 0;
   int sh = iBarShift(_Symbol, InpTimeframe, ts, false);
   return (sh >= 0) ? iTime(_Symbol, InpTimeframe, sh) : 0;
}

bool RecoverTradesToday(const long todayId, int &countOut)
{
   datetime nowTime = TimeCurrent();
   if(!HistorySelect(nowTime - 4 * 86400, nowTime + 3600)) return false;

   ulong seen[]; int n = 0;
   for(int i = 0; i < HistoryDealsTotal(); i++)
   {
      ulong dt = HistoryDealGetTicket(i);
      if(dt == 0) continue;
      if(HistoryDealGetString(dt, DEAL_SYMBOL) != _Symbol) continue;
      if(InpMagicNumber > 0 && (ulong)HistoryDealGetInteger(dt, DEAL_MAGIC) != InpMagicNumber) continue;
      if((ENUM_DEAL_ENTRY)HistoryDealGetInteger(dt, DEAL_ENTRY) != DEAL_ENTRY_IN) continue;
      if(CalcTradingDayId((datetime)HistoryDealGetInteger(dt, DEAL_TIME)) != todayId) continue;

      ulong oid = (ulong)HistoryDealGetInteger(dt, DEAL_ORDER);
      bool dup = false;
      for(int k = 0; k < n; k++) if(seen[k] == oid) { dup = true; break; }
      if(!dup) { ArrayResize(seen, n + 1); seen[n++] = oid; }
   }
   countOut = n;
   return true;
}

bool MatchesEaPosition()
{
   if(PositionGetString(POSITION_SYMBOL) != _Symbol) return false;
   if(InpMagicNumber > 0 && (ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) return false;
   return true;
}

int GetEaPosition(double &avgEntry, datetime &earliestOpen, ulong &posIdent)
{
   double netVol = 0, wPx = 0, absVol = 0;
   avgEntry = 0; earliestOpen = 0; posIdent = 0;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition()) continue;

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
      if(!MatchesEaPosition()) continue;
      if(!g_trade.PositionClose(ticket))
         PrintFormat("[AuLab Breakout] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab Breakout] Closed #%I64u (%s)", ticket, reason);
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
   req.sl = validSl; req.magic = InpMagicNumber; req.deviation = InpSlippagePoints;
   req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   {
      PrintFormat("[AuLab Breakout] OrderCheck blocked: %u (%s)", res.retcode, res.comment);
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
      if(!MatchesEaPosition()) continue;
      double curSL = PositionGetDouble(POSITION_SL), curTP = PositionGetDouble(POSITION_TP);
      if(freezeDist > 0 && curSL > 0 && MathAbs(refPx - curSL) <= freezeDist) continue;
      if(MathAbs(curSL - sl) <= pt * 2.0) continue;
      if(g_trade.PositionModify(t, sl, curTP))
      {
         uint rc = g_trade.ResultRetcode();
         if(rc != TRADE_RETCODE_DONE && rc != TRADE_RETCODE_NO_CHANGES)
            PrintFormat("[AuLab Breakout] SL modify rejected #%I64u: %u", t, rc);
      }
   }
}

//+------------------------------------------------------------------+
//| Lifecycle: OnInit / OnDeinit / OnTick                            |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpLookback < 1 || InpMaxTradesPerDay < 1 || InpAtrPeriod < 1 || InpAtrStopMult <= 0 || InpBreakevenAtr < 0 || InpBreakevenOffset < 0 || InpTrailAtr < 0)
   { Alert("[AuLab Breakout] 参数无效：回看根数、每日次数与ATR倍数必须大于 0，保本/移动参数不能为负。"); return INIT_PARAMETERS_INCORRECT; }
   if(!ValidateFixedLots(InpLots))
   { Alert(StringFormat("[AuLab Breakout] %s 不支持固定 %.2f 手", _Symbol, InpLots)); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   datetime curClosed1 = iTime(_Symbol, InpTimeframe, 1);
   g_curTradeDay = CalcTradingDayId((curClosed1 > 0) ? curClosed1 : TimeCurrent());

   int rec = 0;
   g_historyReady = RecoverTradesToday(g_curTradeDay, rec);
   g_tradesToday = g_historyReady ? rec : 0;
   if(GlobalVariableCheck(GvKey("TradeDay")) && (long)GlobalVariableGet(GvKey("TradeDay")) == g_curTradeDay)
      g_tradesToday = MathMax(g_tradesToday, (int)GlobalVariableGet(GvKey("TradesToday")));
   if(GlobalVariableCheck(GvKey("PendingExit")))
      g_pendingExit = (GlobalVariableGet(GvKey("PendingExit")) > 0.5);
   if(GlobalVariableCheck(GvKey("PosIdent")))
      g_posIdent = (ulong)GlobalVariableGet(GvKey("PosIdent"));

   double ep; datetime eo; ulong pid;
   g_lastPosSign = GetEaPosition(ep, eo, pid);
   if(g_lastPosSign != 0)
   {
      ulong savedPid = g_posIdent;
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

   g_lastBarTime = curClosed1;
   if(g_lastBarTime > 0)
   {
      double atrTmp = 0.0;
      UpdateWilderAtr(g_lastBarTime, atrTmp);
   }
   g_initialized = true;
   SaveState();
   RenderStatusComment(g_lastPosSign, ep);
   PrintFormat("[AuLab Breakout v2.1] Ready %s %s | Lots=%.2f | BE=%.1f(+%.2f) | Today=%d/%d (Netting单EA)",
               _Symbol, EnumToString(InpTimeframe), InpLots, InpBreakevenAtr, InpBreakevenOffset, g_tradesToday, InpMaxTradesPerDay);
   return INIT_SUCCEEDED;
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
   return StringFormat("AuLabIB_%I64u_", InpMagicNumber);
}

double GetFloatingPnl()
{
   double pnl = 0.0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition()) continue;
      pnl += PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
   }
   return pnl;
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

void RenderStatusComment(const int posSign, const double entryPx)
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;
   string pfx = HudPrefix();
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   bool isHedgeAcct = (AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING);
   string modeTag = (InpMagicNumber > 0) ? StringFormat("锁仓隔离 Magic:%I64u", InpMagicNumber) : (isHedgeAcct ? "⚠锁仓账Magic=0" : "净持仓模式");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx);
      Comment(StringFormat("AuLab 日内突破 %s (%s) | %s | 今日:%d/%d | 现价: %.2f | 倒计时: %s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, g_tradesToday, InpMaxTradesPerDay, bid, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Bg", 14, 24, 465, 174);
   UpsertHudLabel(pfx + "Title", 26, 32,
                  StringFormat("AuLab 日内突破通道  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  clrWhite, 9, true);

   if(!g_atrReady)
   {
      UpsertHudLabel(pfx + "R1", 26, 58, "状态: 正在预热历史 K 线与 ATR...", clrGold, 9, true);
      UpsertHudLabel(pfx + "R2", 26, 82, StringFormat("持仓: %s  |  现价: %.2f  |  今日: %d/%d", posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), bid, g_tradesToday, InpMaxTradesPerDay), clrSilver, 9);
      UpsertHudLabel(pfx + "R3", 26, 106, StringFormat("点差: %d/%d  |  K线倒计时: %s", spread, InpMaxSpreadPoints, cd), clrSilver, 9);
      ChartRedraw(0);
      return;
   }

   bool quotaLeft = (g_tradesToday < InpMaxTradesPerDay);
   string quotaTxt = quotaLeft
      ? StringFormat("交易状态: 可开仓 (今日已用 %d / %d 次，收盘不过夜)", g_tradesToday, InpMaxTradesPerDay)
      : StringFormat("交易状态: 今日额度已满 (%d / %d 次，明日重启)", g_tradesToday, InpMaxTradesPerDay);
   UpsertHudLabel(pfx + "R1", 26, 56, quotaTxt, quotaLeft ? clrMediumSeaGreen : clrGold, 9, true);

   double hi = 0.0, lo = 0.0;
   double highBuf[], lowBuf[];
   if(CopyHigh(_Symbol, InpTimeframe, 2, InpLookback, highBuf) == InpLookback &&
      CopyLow(_Symbol, InpTimeframe, 2, InpLookback, lowBuf) == InpLookback)
   { hi = highBuf[ArrayMaximum(highBuf)]; lo = lowBuf[ArrayMinimum(lowBuf)]; }

   if(posSign != 0)
   {
      double pnl = GetFloatingPnl();
      double stopPx = (posSign > 0) ? (entryPx - g_wilderAtr * InpAtrStopMult) : (entryPx + g_wilderAtr * InpAtrStopMult);
      bool beLocked = (InpBreakevenAtr > 0 && ((posSign > 0 ? g_trailAnchor - entryPx : entryPx - g_trailAnchor) >= g_wilderAtr * InpBreakevenAtr));
      if(beLocked)
         stopPx = (posSign > 0) ? MathMax(stopPx, entryPx + InpBreakevenOffset) : MathMin(stopPx, entryPx - InpBreakevenOffset);
      if(InpTrailAtr > 0)
         stopPx = (posSign > 0) ? MathMax(stopPx, g_trailAnchor - g_wilderAtr * InpTrailAtr) : MathMin(stopPx, g_trailAnchor + g_wilderAtr * InpTrailAtr);
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("持仓: %s %.2f手 @ %.2f  |  浮盈: %+.2f USD",
                                  posSign > 0 ? "多单" : "空单", InpLots, entryPx, pnl),
                     pnl >= 0 ? clrMediumSeaGreen : clrTomato, 9, true);
      UpsertHudLabel(pfx + "R4", 26, 122,
                     StringFormat("止损保护: %.2f%s  |  距现价 %.2f",
                                  stopPx, beLocked ? " [已保本]" : "", MathAbs(bid - stopPx)),
                     clrOrange, 9);
   }
   else
   {
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("持仓: 空仓待机  |  现价: %.2f (等待突破上下轨)", bid),
                     clrGainsboro, 9);
      UpsertHudLabel(pfx + "R4", 26, 122,
                     StringFormat("初始止损: %.1f ATR  |  保本触发: %.1f ATR  |  ATR(%d): %.2f",
                                  InpAtrStopMult, InpBreakevenAtr, InpAtrPeriod, g_wilderAtr),
                     clrDeepSkyBlue, 9);
   }

   UpsertHudLabel(pfx + "R3", 26, 100,
                  StringFormat("突破通道(%d): [下轨 %.2f ~ 上轨 %.2f]", InpLookback, lo, hi),
                  clrLightSteelBlue, 9);
   UpsertHudLabel(pfx + "R5", 26, 144,
                  StringFormat("点差: %d/%d  |  K线倒计时: %s  |  手数: %.2f",
                               spread, InpMaxSpreadPoints, cd, InpLots),
                  (InpMaxSpreadPoints > 0 && spread > InpMaxSpreadPoints) ? clrTomato : clrSilver, 9);
   ChartRedraw(0);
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
      g_pendingExit = false; g_lastPosSign = 0; g_trailAnchor = 0; g_posIdent = 0;
      SaveState();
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
            RenderStatusComment(curSign, ep);
         }
      }
      return;
   }

   long tradingDay = CalcTradingDayId(barTime);
   if(tradingDay != g_curTradeDay)
   {
      g_curTradeDay = tradingDay;
      int rec = 0;
      g_historyReady = RecoverTradesToday(tradingDay, rec);
      g_tradesToday = g_historyReady ? rec : 0;
   }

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

   // 1. Session flatten (before indicator readiness check)
   if(IsSessionCloseBar(barTime))
   {
      double atrTmp = 0; UpdateWilderAtr(barTime, atrTmp);
      if(posSign != 0 && !CloseAllEaPositions("session close flat")) g_pendingExit = true;
      g_lastBarTime = barTime;
      RenderStatusComment(0, 0.0);
      SaveState();
      return;
   }

   if(iBars(_Symbol, InpTimeframe) < MathMax(InpLookback + 2, InpAtrPeriod + 2)) return;

   double closePx = iClose(_Symbol, InpTimeframe, 1);
   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
   double atrVal  = 0;
   if(closePx <= 0 || highPx <= 0 || lowPx <= 0 || !UpdateWilderAtr(barTime, atrVal))
      return; // transient sync miss -> retry next tick cleanly

   // 2. Manage open position
   bool isPreFill = (g_entryBarTime > 0 && barTime < g_entryBarTime);
   if(posSign != 0 && !isPreFill)
   {
      if(g_trailAnchor <= 0) g_trailAnchor = entryPx;
      if(g_entryBarTime == 0 || barTime > g_entryBarTime || (g_entryExactTime - g_entryBarTime <= 2))
         g_trailAnchor = (posSign > 0) ? MathMax(g_trailAnchor, highPx) : MathMin(g_trailAnchor, lowPx);

      double stopPx = (posSign > 0) ? (entryPx - atrVal * InpAtrStopMult) : (entryPx + atrVal * InpAtrStopMult);
      bool beLocked = (InpBreakevenAtr > 0 && ((posSign > 0 ? g_trailAnchor - entryPx : entryPx - g_trailAnchor) >= atrVal * InpBreakevenAtr));
      if(beLocked)
         stopPx = (posSign > 0) ? MathMax(stopPx, entryPx + InpBreakevenOffset) : MathMin(stopPx, entryPx - InpBreakevenOffset);
      if(InpTrailAtr > 0)
         stopPx = (posSign > 0) ? MathMax(stopPx, g_trailAnchor - atrVal * InpTrailAtr) : MathMin(stopPx, g_trailAnchor + atrVal * InpTrailAtr);

      if((posSign > 0 && closePx <= stopPx) || (posSign < 0 && closePx >= stopPx))
      {
         if(!CloseAllEaPositions(StringFormat("atr_exit @ %.2f", stopPx))) g_pendingExit = true;
         else { g_lastPosSign = 0; g_trailAnchor = 0; g_posIdent = 0; }
      }
      else
      {
         SyncHardStop(posSign, stopPx);
      }

      g_lastBarTime = barTime;
      RenderStatusComment(g_lastPosSign, entryPx);
      SaveState();
      return;
   }

   // 3. Evaluate breakout entry
   double highBuf[], lowBuf[];
   if(CopyHigh(_Symbol, InpTimeframe, 2, InpLookback, highBuf) != InpLookback ||
      CopyLow(_Symbol, InpTimeframe, 2, InpLookback, lowBuf) != InpLookback)
      return;

   g_lastBarTime = barTime;
   double highest = highBuf[ArrayMaximum(highBuf)], lowest = lowBuf[ArrayMinimum(lowBuf)];
   RenderStatusComment(posSign, entryPx);

   if(!g_historyReady || isPreFill || g_tradesToday >= InpMaxTradesPerDay) { SaveState(); return; }
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints) { SaveState(); return; }

   int sigDir = (closePx > highest) ? 1 : ((closePx < lowest) ? -1 : 0);
   if(sigDir == 0) { SaveState(); return; }

   double sl = 0, rawSl = (sigDir > 0) ? (SymbolInfoDouble(_Symbol, SYMBOL_ASK) - atrVal * InpAtrStopMult)
                                        : (SymbolInfoDouble(_Symbol, SYMBOL_BID) + atrVal * InpAtrStopMult);
   ENUM_ORDER_TYPE otype = (sigDir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   string tag = (sigDir > 0) ? "AuLab_Breakout_Long" : "AuLab_Breakout_Short";
   if(!ValidateAndCheckOrder(otype, sigDir, rawSl, sl, tag)) { SaveState(); return; }

   bool sent = (sigDir > 0) ? g_trade.Buy(InpLots, _Symbol, 0, sl, 0, tag) : g_trade.Sell(InpLots, _Symbol, 0, sl, 0, tag);
   if(sent && (g_trade.ResultRetcode() == TRADE_RETCODE_DONE || g_trade.ResultRetcode() == TRADE_RETCODE_DONE_PARTIAL || g_trade.ResultRetcode() == TRADE_RETCODE_PLACED))
   {
      g_tradesToday++;
      g_lastPosSign = GetEaPosition(entryPx, eo, g_posIdent);
      g_trailAnchor = (entryPx > 0) ? entryPx : g_trade.ResultPrice();
      g_entryExactTime = (eo > 0) ? eo : TimeCurrent();
      g_entryBarTime   = BarOpenOf(g_entryExactTime);
   }
   SaveState();
}
//+------------------------------------------------------------------+
