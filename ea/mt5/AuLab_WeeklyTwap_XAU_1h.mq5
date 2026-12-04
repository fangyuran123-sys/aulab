//+------------------------------------------------------------------+
//|                                   AuLab_WeeklyTwap_XAU_1h.mq5    |
//|   1:1 port of AuLab builtin_weekly_twap_retest                   |
//|   零魔法参数周度 TWAP 价值迁移 + 影线回踩企稳 + 0.25%/ATR 定仓     |
//|   + 5.0 ATR 收盘确认吊灯止损 + 暗色 HUD 看板 + Magic 隔离         |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "AuLab 周度 TWAP 价值回踩趋势 (双通道全过 DUAL_PASS · 零指标魔法参数 + 周度TWAP回踩 + ATR定仓 + 5 ATR吊灯 + 暗色HUD + Magic隔离)"

#include <Trade/Trade.mqh>

//--- 仓位与周期设置
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input int             InpBrokerUtcOffsetHours  = 2;            // 券商服务器时区相对UTC偏移小时(常见冬令+2/夏令+3/UTC填0)
input bool            InpUseAtrSizing          = true;         // true=按ATR动态风险定仓(复利); false=固定手数
input double          InpRiskPctPerAtr         = 0.25;         // 每1倍ATR风险占净值(%) (原版默认 0.25%)
input double          InpFixedLots             = 0.04;         // 固定下单手数 (仅关闭动态定仓时生效)
input double          InpMaxLots               = 1.00;         // 单笔动态下单最大手数上限

//--- 风控参数 (1:1 builtin_weekly_twap_retest)
input int             InpAtrPeriod             = 14;           // 风控 Wilder ATR 周期
input double          InpTrailAtr              = 5.0;          // 吊灯追踪回撤 ATR 倍数
input int             InpReentryBars           = 0;            // 止损后同向冷却突破根数 (原版默认 0=不限制)

//--- 实盘执行、账户隔离与图表看板
input ulong           InpMagicNumber           = 202618;       // EA Magic号 (0=Netting全仓; >0=锁仓Magic隔离)
input bool            InpBrokerHardStop        = false;        // false=收盘触发吊灯(与回测一致); true=同步服务端SL
input int             InpMaxSpreadPoints       = 80;           // 最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示左上角暗色中文状态看板 (HUD)
input bool            InpShowChartLines        = true;         // 在图表绘制本周TWAP、上周TWAP与吊灯止损线

//--- Global state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastCommentTs  = 0;
datetime                g_entryExactTime = 0;
datetime                g_entryBarTime   = 0;
datetime                g_exitLongTime   = 0;
datetime                g_exitShortTime  = 0;
ulong                   g_posIdent       = 0;
int                     g_lastPosSign    = 0;
double                  g_entryPx        = 0.0;
double                  g_peakFav        = 0.0;
bool                    g_pendingExit    = false;

//--- Streaming Weekly TWAP + Wilder ATR state
bool                    g_indReady       = false;
datetime                g_indLastBar     = 0;
double                  g_atr            = 0.0;
long                    g_curWeekId      = 0;
double                  g_weekPriceSum   = 0.0;
int                     g_weekCount      = 0;
double                  g_curTwap        = 0.0;
double                  g_prevBarTwap    = 0.0;
double                  g_priorWeekTwap  = 0.0;

//+------------------------------------------------------------------+
//| State persistence                                                |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_WeeklyTWAP_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("PosIdent"),  (double)g_posIdent);
   GlobalVariableSet(GvKey("LastSign"),  (double)g_lastPosSign);
   GlobalVariableSet(GvKey("EntryPx"),   g_entryPx);
   GlobalVariableSet(GvKey("PeakFav"),   g_peakFav);
   GlobalVariableSet(GvKey("ExitLong"),  (double)g_exitLongTime);
   GlobalVariableSet(GvKey("ExitShort"), (double)g_exitShortTime);
   GlobalVariableSet(GvKey("PendingEx"), g_pendingExit ? 1.0 : 0.0);
}

//+------------------------------------------------------------------+
//| Lot sizing (1:1 atr_unit_size + broker step normalization)       |
//+------------------------------------------------------------------+
double NormalizeLotSize(const double rawLots)
{
   double minLot = 0, maxLot = 0, stepLot = 0;
   if(!SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN, minLot) ||
      !SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX, maxLot) ||
      !SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP, stepLot) ||
      minLot <= 0 || maxLot <= 0 || stepLot <= 0)
      return 0.0;

   double cap = MathMin(maxLot, MathMax(minLot, InpMaxLots));
   double clamped = MathMax(minLot, MathMin(cap, rawLots));
   double steps = MathFloor((clamped - minLot + 1e-9) / stepLot);
   double lots = minLot + steps * stepLot;
   return NormalizeDouble(MathMax(minLot, MathMin(cap, lots)), 2);
}

double CalcOrderLots(const double atrVal)
{
   if(!InpUseAtrSizing) return NormalizeLotSize(InpFixedLots);
   if(atrVal <= 1e-9 || InpRiskPctPerAtr <= 0.0) return 0.0;

   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   if(equity <= 0.0) return 0.0;

   double tickSize = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double tickVal  = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double cSize    = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_CONTRACT_SIZE);
   double perPrice = (tickSize > 0.0 && tickVal > 0.0) ? (tickVal / tickSize) : MathMax(1.0, cSize);
   if(perPrice <= 1e-9) return 0.0;

   double riskMoney = equity * (InpRiskPctPerAtr / 100.0);
   double rawLots   = riskMoney / (atrVal * perPrice);
   return NormalizeLotSize(rawLots);
}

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
//| NY 17:00 Trading Day & ISO Week ID (US DST aware, 1:1 XAU rules) |
//+------------------------------------------------------------------+
bool IsUsDstUtc(const datetime utcTs)
{
   MqlDateTime t;
   TimeToStruct(utcTs, t);
   if(t.mon < 3 || t.mon > 11) return false;
   if(t.mon > 3 && t.mon < 11) return true;

   // Compute 2nd Sunday in March (07:00 UTC) and 1st Sunday in November (06:00 UTC)
   MqlDateTime m1;
   m1.year = t.year; m1.mon = t.mon; m1.day = 1; m1.hour = 0; m1.min = 0; m1.sec = 0;
   datetime firstOfMonth = StructToTime(m1);
   MqlDateTime fStruct;
   TimeToStruct(firstOfMonth, fStruct);
   int firstSundayDay = 1 + ((7 - fStruct.day_of_week) % 7);

   if(t.mon == 3)
   {
      int secondSunday = firstSundayDay + 7;
      if(t.day > secondSunday) return true;
      if(t.day < secondSunday) return false;
      return (t.hour >= 7);
   }
   // November
   if(t.day < firstSundayDay) return true;
   if(t.day > firstSundayDay) return false;
   return (t.hour < 6);
}

long ComputeXauTradingWeekId(const datetime brokerBarTime)
{
   datetime utcTs = brokerBarTime - (datetime)(InpBrokerUtcOffsetHours * 3600);
   int nyOffset   = IsUsDstUtc(utcTs) ? -4 : -5;
   datetime nyTs  = utcTs + (datetime)(nyOffset * 3600);

   MqlDateTime ny;
   TimeToStruct(nyTs, ny);
   long dayEpoch = (long)(nyTs - (ny.hour * 3600 + ny.min * 60 + ny.sec));
   if(ny.hour >= 17) dayEpoch += 86400;

   MqlDateTime td;
   TimeToStruct((datetime)dayEpoch, td);
   if(td.day_of_week == 6)      dayEpoch += 2 * 86400; // Sat -> Mon
   else if(td.day_of_week == 0) dayEpoch += 86400;     // Sun -> Mon

   MqlDateTime tdAdj;
   TimeToStruct((datetime)dayEpoch, tdAdj);
   int daysSinceMon = (tdAdj.day_of_week == 0) ? 6 : (tdAdj.day_of_week - 1);
   return (dayEpoch - (long)daysSinceMon * 86400) / 86400; // Unique Monday day-number per ISO week
}

//+------------------------------------------------------------------+
//| Streaming Weekly TWAP + Wilder ATR(14)                           |
//+------------------------------------------------------------------+
void StepWeeklyTwap(const datetime barTime, const double h, const double lo, const double c)
{
   long wk = ComputeXauTradingWeekId(barTime);
   g_prevBarTwap = g_curTwap;
   if(wk != g_curWeekId)
   {
      if(g_weekCount > 0) g_priorWeekTwap = g_weekPriceSum / (double)g_weekCount;
      g_curWeekId    = wk;
      g_weekPriceSum = 0.0;
      g_weekCount    = 0;
   }
   g_weekPriceSum += (h + lo + c) / 3.0;
   g_weekCount++;
   g_curTwap = g_weekPriceSum / (double)g_weekCount;
}

bool UpdateIndicators(const datetime barOpenTime)
{
   if(g_indReady && barOpenTime == g_indLastBar) return true;
   if(g_indReady && barOpenTime > g_indLastBar)
   {
      if(iTime(_Symbol, InpTimeframe, 2) != g_indLastBar) g_indReady = false;
   }

   int minBars = MathMax(InpAtrPeriod + 5, 300);
   if(!g_indReady)
   {
      int avail = iBars(_Symbol, InpTimeframe);
      int count = MathMin(avail - 1, 2000);
      if(count < minBars) return false;

      datetime times[]; double highs[], lows[], closes[];
      ArraySetAsSeries(times, false); ArraySetAsSeries(highs, false);
      ArraySetAsSeries(lows, false);  ArraySetAsSeries(closes, false);
      if(CopyTime(_Symbol, InpTimeframe, 1, count, times) != count ||
         CopyHigh(_Symbol, InpTimeframe, 1, count, highs) != count ||
         CopyLow(_Symbol, InpTimeframe, 1, count, lows) != count ||
         CopyClose(_Symbol, InpTimeframe, 1, count, closes) != count)
         return false;

      // Seed Wilder ATR
      double trSum = 0.0;
      for(int i = 1; i <= InpAtrPeriod; i++)
         trSum += MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
      double atr = trSum / (double)InpAtrPeriod;

      g_curWeekId     = 0;
      g_weekPriceSum  = 0.0;
      g_weekCount     = 0;
      g_curTwap       = 0.0;
      g_prevBarTwap   = 0.0;
      g_priorWeekTwap = 0.0;

      for(int i = 0; i < count; i++)
      {
         if(i > InpAtrPeriod)
         {
            double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
            atr = ((double)(InpAtrPeriod - 1) * atr + tr) / (double)InpAtrPeriod;
         }
         StepWeeklyTwap(times[i], highs[i], lows[i], closes[i]);
      }

      g_atr        = atr;
      g_indLastBar = times[count - 1];
      g_indReady   = true;
      return true;
   }

   double highs[], lows[], closes[];
   ArraySetAsSeries(highs, false); ArraySetAsSeries(lows, false); ArraySetAsSeries(closes, false);
   if(CopyHigh(_Symbol, InpTimeframe, 1, 2, highs) != 2 ||
      CopyLow(_Symbol, InpTimeframe, 1, 2, lows) != 2 ||
      CopyClose(_Symbol, InpTimeframe, 1, 2, closes) != 2)
      return false;

   double tr = MathMax(highs[1] - lows[1], MathMax(MathAbs(highs[1] - closes[0]), MathAbs(lows[1] - closes[0])));
   g_atr = ((double)(InpAtrPeriod - 1) * g_atr + tr) / (double)InpAtrPeriod;
   StepWeeklyTwap(barOpenTime, highs[1], lows[1], closes[1]);
   g_indLastBar = barOpenTime;
   return true;
}

//+------------------------------------------------------------------+
//| Position helpers                                                 |
//+------------------------------------------------------------------+
bool MatchesEaPosition()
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
      if(!MatchesEaPosition()) continue;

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

bool CloseAllEaPositions(const string reason)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition()) continue;
      if(!g_trade.PositionClose(ticket))
         PrintFormat("[AuLab WeeklyTWAP] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab WeeklyTWAP] Closed #%I64u (%s)", ticket, reason);
   }
   double ep; datetime eo; ulong pid;
   return (GetEaPosition(ep, eo, pid) == 0);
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
      if(!MatchesEaPosition()) continue;
      double curSL = PositionGetDouble(POSITION_SL), curTP = PositionGetDouble(POSITION_TP);
      if(freezeDist > 0 && curSL > 0 && MathAbs(refPx - curSL) <= freezeDist) continue;
      if(MathAbs(curSL - sl) <= pt * 2.0) continue;
      g_trade.PositionModify(t, sl, curTP);
   }
}

bool OpenDirection(const int dir, const double lots, const string tag)
{
   if(lots <= 0.0) return false;
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
   { PrintFormat("[AuLab WeeklyTWAP] Spread %d > %d, skip %s", SymbolInfoInteger(_Symbol, SYMBOL_SPREAD), InpMaxSpreadPoints, tag); return false; }

   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   MqlTradeRequest req; MqlTradeCheckResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL; req.symbol = _Symbol; req.volume = lots; req.type = otype;
   req.price = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   req.magic = InpMagicNumber; req.deviation = InpSlippagePoints; req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   { PrintFormat("[AuLab WeeklyTWAP] OrderCheck blocked: %u (%s)", res.retcode, res.comment); return false; }

   bool sent = (dir > 0) ? g_trade.Buy(lots, _Symbol, 0, 0, 0, tag) : g_trade.Sell(lots, _Symbol, 0, 0, 0, tag);
   if(!sent)
   { PrintFormat("[AuLab WeeklyTWAP] Order failed: %u (%s)", g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription()); return false; }

   double ep; datetime eo; ulong pid;
   g_lastPosSign    = GetEaPosition(ep, eo, pid);
   g_posIdent       = pid;
   g_entryPx        = (ep > 0) ? ep : req.price;
   g_entryExactTime = (eo > 0) ? eo : TimeCurrent();
   g_entryBarTime   = BarOpenOf(g_entryExactTime);
   g_peakFav        = g_entryPx;

   double sl = (dir > 0) ? (g_peakFav - g_atr * InpTrailAtr) : (g_peakFav + g_atr * InpTrailAtr);
   SyncHardStop(dir, sl);
   return true;
}

bool PassesReentryCooldown(const int dir, const double closePx)
{
   if(InpReentryBars <= 0) return true;
   datetime exitTime = (dir > 0) ? g_exitLongTime : g_exitShortTime;
   if(exitTime <= 0) return true;
   int exitShift = iBarShift(_Symbol, InpTimeframe, exitTime, false);
   if(exitShift < 0) return true;
   int barsSince = exitShift - 1;
   if(barsSince > InpReentryBars) return true;

   double buf[];
   ArraySetAsSeries(buf, false);
   if(dir > 0)
   {
      if(CopyHigh(_Symbol, InpTimeframe, 2, InpReentryBars, buf) != InpReentryBars) return false;
      double mx = buf[0];
      for(int i = 1; i < InpReentryBars; i++) if(buf[i] > mx) mx = buf[i];
      return (closePx > mx);
   }
   else
   {
      if(CopyLow(_Symbol, InpTimeframe, 2, InpReentryBars, buf) != InpReentryBars) return false;
      double mn = buf[0];
      for(int i = 1; i < InpReentryBars; i++) if(buf[i] < mn) mn = buf[i];
      return (closePx < mn);
   }
}

//+------------------------------------------------------------------+
//| Dark HUD Dashboard & Chart Lines                                 |
//+------------------------------------------------------------------+
string FormatCountdown(const datetime curBarOpen)
{
   if(curBarOpen <= 0) return "--:--";
   long rem = (long)(curBarOpen + PeriodSeconds(InpTimeframe)) - (long)TimeCurrent();
   if(rem < 0) rem = 0;
   return StringFormat("%02I64d:%02I64d", rem / 60, rem % 60);
}

string HudPrefix()
{
   return StringFormat("AuLabWTW_%I64u_", InpMagicNumber);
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

void UpsertHLine(const string lineName, const bool show, const double px, const color clr, const ENUM_LINE_STYLE style, const int width, const string label)
{
   if(!show || px <= 0.0)
   {
      if(ObjectFind(0, lineName) >= 0) ObjectDelete(0, lineName);
      return;
   }
   if(ObjectFind(0, lineName) < 0)
   {
      ObjectCreate(0, lineName, OBJ_HLINE, 0, 0, px);
      ObjectSetInteger(0, lineName, OBJPROP_SELECTABLE, false);
   }
   ObjectSetDouble(0, lineName, OBJPROP_PRICE, px);
   ObjectSetInteger(0, lineName, OBJPROP_COLOR, clr);
   ObjectSetInteger(0, lineName, OBJPROP_STYLE, style);
   ObjectSetInteger(0, lineName, OBJPROP_WIDTH, width);
   ObjectSetString(0, lineName, OBJPROP_TEXT, label);
}

void RenderStatusDashboard()
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;

   double entryPx, curVol, floatPnl, brokerSl;
   datetime eo; ulong pid;
   int posSign = GetEaPositionEx(entryPx, eo, pid, curVol, floatPnl, brokerSl);
   double stopPx = (posSign > 0) ? (g_peakFav - g_atr * InpTrailAtr) : ((posSign < 0) ? (g_peakFav + g_atr * InpTrailAtr) : 0.0);

   string pfx = HudPrefix();
   UpsertHLine(pfx + "ChandelierSL", InpShowChartLines && posSign != 0, stopPx,
               posSign > 0 ? clrDodgerBlue : clrTomato, STYLE_DASH, 2,
               StringFormat("TWAP吊灯止损 %.2f", stopPx));
   UpsertHLine(pfx + "CurTwap", InpShowChartLines && g_indReady && g_curTwap > 0.0, g_curTwap,
               clrDeepSkyBlue, STYLE_SOLID, 1, StringFormat("本周TWAP %.2f", g_curTwap));
   UpsertHLine(pfx + "PriorTwap", InpShowChartLines && g_indReady && g_priorWeekTwap > 0.0, g_priorWeekTwap,
               clrMediumOrchid, STYLE_DOT, 1, StringFormat("上周TWAP基准 %.2f", g_priorWeekTwap));

   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   bool isHedgeAcct = (AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING);
   string modeTag = (InpMagicNumber > 0) ? StringFormat("锁仓隔离 Magic:%I64u", InpMagicNumber) : (isHedgeAcct ? "⚠锁仓账Magic=0" : "净持仓模式");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx + "Hud_");
      Comment(StringFormat("AuLab 周度TWAP %s (%s) | %s | 本周:%.2f 上周:%.2f | 现价:%.2f | 倒计时:%s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, g_curTwap, g_priorWeekTwap, bid, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Hud_Bg", 14, 24, 504, 176);
   color titleClr = (InpMagicNumber == 0 && isHedgeAcct) ? clrOrangeRed : clrWhite;
   UpsertHudLabel(pfx + "Hud_Title", 26, 32,
                  StringFormat("AuLab 周度 TWAP 回踩 · 双通道全过  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  titleClr, 9, true);

   if(!g_indReady || g_priorWeekTwap <= 0.0)
   {
      UpsertHudLabel(pfx + "Hud_R1", 26, 58, "状态: 正在预热本周与上周交易日 TWAP...", clrGold, 9, true);
      UpsertHudLabel(pfx + "Hud_R2", 26, 82, StringFormat("持仓: %s  |  现价: %.2f", posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), bid), clrSilver, 9);
      UpsertHudLabel(pfx + "Hud_R3", 26, 106, StringFormat("点差: %d/%d  |  K线倒计时: %s", spread, InpMaxSpreadPoints, cd), clrSilver, 9);
      ChartRedraw(0);
      return;
   }

   bool bullWeek = (g_curTwap > g_priorWeekTwap);
   string sigStr = bullWeek
                   ? StringFormat("周度重心上移(偏多) · 等待影线回踩 <= %.2f 并收阳站稳", g_curTwap)
                   : StringFormat("周度重心下移(偏空) · 等待影线反抽 >= %.2f 并收阴受阻", g_curTwap);
   color sigClr = bullWeek ? clrLimeGreen : clrTomato;
   UpsertHudLabel(pfx + "Hud_R1", 26, 58, sigStr, sigClr, 9, true);

   if(posSign != 0)
   {
      color pnlClr = (floatPnl >= 0.0) ? clrLimeGreen : clrTomato;
      UpsertHudLabel(pfx + "Hud_R2", 26, 82,
                     StringFormat("持仓: %s %.2f手 @ %.2f  |  浮盈: %+.2f  |  吊灯止损: %.2f",
                                  posSign > 0 ? "多单" : "空单", curVol, entryPx, floatPnl, stopPx),
                     pnlClr, 9);
   }
   else
   {
      double nextLots = CalcOrderLots(g_atr);
      UpsertHudLabel(pfx + "Hud_R2", 26, 82,
                     StringFormat("持仓: 空仓待机  |  现价: %.2f  |  下次预估下单: %.2f手", bid, nextLots),
                     clrSilver, 9);
   }

   UpsertHudLabel(pfx + "Hud_R3", 26, 106,
                  StringFormat("本周TWAP(%d根): %.2f  |  上周TWAP基准: %.2f  |  差值: %+.2f",
                               g_weekCount, g_curTwap, g_priorWeekTwap, g_curTwap - g_priorWeekTwap),
                  clrDeepSkyBlue, 9);

   string szTag = InpUseAtrSizing
                  ? StringFormat("ATR动态定仓(%.2f%%/ATR, 上限%.2f手)", InpRiskPctPerAtr, InpMaxLots)
                  : StringFormat("固定手数(%.2f手)", InpFixedLots);
   UpsertHudLabel(pfx + "Hud_R4", 26, 130,
                  StringFormat("仓位: %s  |  ATR(%d): %.2f  |  吊灯: %.1f ATR", szTag, InpAtrPeriod, g_atr, InpTrailAtr),
                  clrSilver, 9);

   UpsertHudLabel(pfx + "Hud_R5", 26, 154,
                  StringFormat("点差: %d/%d  |  K线倒计时: %s  |  服务器UTC偏移: %+dh  |  Magic: %I64u",
                               spread, InpMaxSpreadPoints, cd, InpBrokerUtcOffsetHours, InpMagicNumber),
                  clrDarkGray, 9);
   ChartRedraw(0);
}

//+------------------------------------------------------------------+
//| Lifecycle                                                        |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpAtrPeriod < 2 || InpTrailAtr <= 0.0 || InpReentryBars < 0)
   { Alert("[AuLab WeeklyTWAP] 参数无效，请检查 ATR 与吊灯参数。"); return INIT_PARAMETERS_INCORRECT; }
   if(!InpUseAtrSizing && !ValidateFixedLots(InpFixedLots))
   { Alert(StringFormat("[AuLab WeeklyTWAP] %s 不支持固定 %.2f 手", _Symbol, InpFixedLots)); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   if(GlobalVariableCheck(GvKey("PosIdent")))  g_posIdent      = (ulong)GlobalVariableGet(GvKey("PosIdent"));
   if(GlobalVariableCheck(GvKey("PendingEx"))) g_pendingExit   = (GlobalVariableGet(GvKey("PendingEx")) > 0.5);
   if(GlobalVariableCheck(GvKey("ExitLong")))  g_exitLongTime  = (datetime)GlobalVariableGet(GvKey("ExitLong"));
   if(GlobalVariableCheck(GvKey("ExitShort"))) g_exitShortTime = (datetime)GlobalVariableGet(GvKey("ExitShort"));

   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0) UpdateIndicators(g_lastBarTime);

   double ep; datetime eo; ulong pid;
   g_lastPosSign = GetEaPosition(ep, eo, pid);
   if(g_lastPosSign != 0)
   {
      ulong savedPid   = g_posIdent;
      g_posIdent       = pid;
      g_entryPx        = ep;
      g_entryExactTime = eo;
      g_entryBarTime   = BarOpenOf(eo);
      g_peakFav        = ep;
      if(savedPid == pid && GlobalVariableCheck(GvKey("PeakFav")))
      {
         double sp = GlobalVariableGet(GvKey("PeakFav"));
         g_peakFav = (g_lastPosSign > 0) ? MathMax(g_peakFav, sp) : MathMin(g_peakFav, sp);
      }
   }

   g_initialized = true;
   SaveState();
   RenderStatusDashboard();
   PrintFormat("[AuLab WeeklyTWAP v1.0] Ready %s %s | UTC_Off=%+d ATR=%d Trail=%.1f | Dynamic=%s(%.2f%%) Magic=%I64u",
               _Symbol, EnumToString(InpTimeframe), InpBrokerUtcOffsetHours, InpAtrPeriod, InpTrailAtr,
               InpUseAtrSizing ? "ON" : "OFF", InpRiskPctPerAtr, InpMagicNumber);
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
      g_pendingExit = false; g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0.0;
      SaveState();
      RenderStatusDashboard();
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
            if(!g_indReady && g_lastBarTime > 0) UpdateIndicators(g_lastBarTime);
            RenderStatusDashboard();
         }
      }
      return;
   }

   if(!UpdateIndicators(barTime)) return;

   double openPx  = iOpen(_Symbol, InpTimeframe, 1);
   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
   double closePx = iClose(_Symbol, InpTimeframe, 1);
   if(closePx <= 0.0 || g_atr <= 1e-12) { g_lastBarTime = barTime; return; }

   double entryPx; datetime eo; ulong pid;
   int posSign = GetEaPosition(entryPx, eo, pid);
   if(posSign != g_lastPosSign || (pid != 0 && pid != g_posIdent))
   {
      g_lastPosSign    = posSign;
      g_posIdent       = pid;
      g_entryPx        = (posSign != 0) ? entryPx : 0.0;
      g_entryExactTime = eo;
      g_entryBarTime   = BarOpenOf(eo);
      g_peakFav        = (posSign != 0) ? entryPx : 0.0;
   }

   bool isPreFill = (g_entryBarTime > 0 && barTime < g_entryBarTime);
   g_lastBarTime = barTime;
   if(isPreFill) { SaveState(); RenderStatusDashboard(); return; }

   // 1. Update peak favorable close & evaluate Chandelier exit (1:1 trade_chandelier_signal)
   if(posSign != 0)
   {
      if(g_entryBarTime == 0 || barTime > g_entryBarTime || (g_entryExactTime - g_entryBarTime <= 2))
         g_peakFav = (posSign > 0) ? MathMax(g_peakFav, closePx) : MathMin(g_peakFav, closePx);

      double retreat  = (double)posSign * (g_peakFav - closePx);
      double stopDist = g_atr * InpTrailAtr;
      if(retreat > 0.0 && retreat >= stopDist)
      {
         if(!CloseAllEaPositions("weekly_twap_chandelier")) g_pendingExit = true;
         else { g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0.0; }
         if(posSign > 0) g_exitLongTime  = barTime;
         else            g_exitShortTime = barTime;
         SaveState();
         RenderStatusDashboard();
         return;
      }
      double sl = (posSign > 0) ? (g_peakFav - stopDist) : (g_peakFav + stopDist);
      SyncHardStop(posSign, sl);
   }

   // 2. Weekly TWAP migration + prior-bar TWAP retest signal (1:1 builtin_weekly_twap_retest)
   int dir = 0;
   if(g_weekCount >= 2 && g_priorWeekTwap > 0.0 && g_prevBarTwap > 0.0)
   {
      if(g_curTwap > g_priorWeekTwap && lowPx <= g_prevBarTwap && g_prevBarTwap < closePx && closePx > openPx)
         dir = 1;
      else if(g_curTwap < g_priorWeekTwap && highPx >= g_prevBarTwap && g_prevBarTwap > closePx && closePx < openPx)
         dir = -1;
   }

   if(dir != 0 && dir * posSign <= 0)
   {
      double lots = CalcOrderLots(g_atr);
      if(lots > 0.0 && PassesReentryCooldown(dir, closePx))
      {
         bool ok = true;
         if(posSign != 0)
         {
            ok = CloseAllEaPositions("weekly_twap_reverse");
            if(!ok) g_pendingExit = true;
         }
         if(ok) OpenDirection(dir, lots, dir > 0 ? "WeeklyTWAP_Long" : "WeeklyTWAP_Short");
      }
   }

   RenderStatusDashboard();
   SaveState();
}
//+------------------------------------------------------------------+
