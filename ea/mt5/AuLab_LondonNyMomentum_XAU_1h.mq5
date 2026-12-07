//+------------------------------------------------------------------+
//|                               AuLab_LondonNyMomentum_XAU_1h.mq5  |
//|     1:1 port of AuLab builtin_london_ny_momentum (1h default)    |
//|  London-NY Core Session Breakout + Macro Slope + ATR Chandelier  |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "欧美核心时段动量延续 (1h · UTC 07-16主力窗口 · 支持锁仓Magic隔离 / 净持仓双模式 + 暗色HUD)"

#include <Trade/Trade.mqh>

//--- Input parameters (1:1 AuLab builtin_london_ny_momentum)
input double          InpLots                  = 0.04;         // 固定下单手数
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input int             InpStartHourUtc          = 7;            // 欧美窗口开始小时 (UTC)
input int             InpEndHourUtc            = 16;           // 欧美窗口结束小时 (UTC)
input int             InpBrokerUtcOffsetHours  = 2;            // MT5券商服务器相对UTC小时偏移 (主流冬令时+2 / 夏令时+3 / 纯UTC填0)
input int             InpBreakoutPeriod        = 12;           // 突破回看根数
input int             InpMacroEma              = 120;          // 宏观趋势 EMA
input int             InpSlopeBars             = 6;            // EMA 斜率回看根数
input int             InpAtrPeriod             = 14;           // Wilder ATR 周期
input double          InpStopAtr               = 2.5;          // 初始止损 ATR 倍数
input double          InpTrailAtr              = 5.5;          // 吊灯追踪 ATR 倍数
input ulong           InpMagicNumber           = 202607;       // EA Magic号 (0=净持仓全仓; >0=锁仓按Magic隔离)
input bool            InpBrokerHardStop        = false;        // false=按K线收盘触发止损; true=同步服务端硬止损
input int             InpMaxSpreadPoints       = 80;           // 实盘最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示图表暗色状态面板 (false=简洁文字)

//--- Global state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
bool                    g_indReady       = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastCommentTs  = 0;
bool                    g_pendingExit    = false;

double                  g_atrVal         = 0.0;
double                  g_macroNow       = 0.0;
double                  g_macroPrev      = 0.0;
double                  g_hhVal          = 0.0;
double                  g_llVal          = 0.0;

int                     g_lastPosSign    = 0;
ulong                   g_posIdent       = 0;
double                  g_entryPx        = 0.0;
double                  g_peakFav        = 0.0;
double                  g_stopPx         = 0.0;

string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_LdnNy_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

string HudPrefix()
{
   return StringFormat("AuLabLdnNy_%I64u_", InpMagicNumber);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("PosSign"),   (double)g_lastPosSign);
   GlobalVariableSet(GvKey("PosId"),     (double)g_posIdent);
   GlobalVariableSet(GvKey("EntryPx"),   g_entryPx);
   GlobalVariableSet(GvKey("PeakFav"),   g_peakFav);
   GlobalVariableSet(GvKey("StopPx"),    g_stopPx);
   GlobalVariableSet(GvKey("PendingEx"), g_pendingExit ? 1.0 : 0.0);
}

ENUM_ORDER_TYPE_FILLING ResolveFillingMode()
{
   long fm = SymbolInfoInteger(_Symbol, SYMBOL_FILLING_MODE);
   if((fm & SYMBOL_FILLING_FOK) == SYMBOL_FILLING_FOK) return ORDER_FILLING_FOK;
   if((fm & SYMBOL_FILLING_IOC) == SYMBOL_FILLING_IOC) return ORDER_FILLING_IOC;
   return ORDER_FILLING_RETURN;
}

int BarUtcHour(const datetime serverBarTime)
{
   datetime utcTime = serverBarTime - (datetime)(InpBrokerUtcOffsetHours * 3600);
   MqlDateTime dt;
   TimeToStruct(utcTime, dt);
   return dt.hour;
}

bool IsInSessionUtc(const int utcHr)
{
   if(InpStartHourUtc <= InpEndHourUtc)
      return (utcHr >= InpStartHourUtc && utcHr <= InpEndHourUtc);
   return (utcHr >= InpStartHourUtc || utcHr <= InpEndHourUtc);
}

bool IsOwnPosition()
{
   if(PositionGetString(POSITION_SYMBOL) != _Symbol) return false;
   if(InpMagicNumber > 0 && (ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) return false;
   return true;
}

int GetEaPosition(double &entryPx, ulong &posId)
{
   entryPx = 0.0; posId = 0;
   double net = 0.0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!IsOwnPosition()) continue;
      double vol = PositionGetDouble(POSITION_VOLUME);
      ENUM_POSITION_TYPE pt = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
      net += (pt == POSITION_TYPE_BUY) ? vol : -vol;
      entryPx = PositionGetDouble(POSITION_PRICE_OPEN);
      posId   = (ulong)PositionGetInteger(POSITION_IDENTIFIER);
   }
   return (net > 1e-6) ? 1 : ((net < -1e-6) ? -1 : 0);
}

double GetFloatingPnl()
{
   double pnl = 0.0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!IsOwnPosition()) continue;
      pnl += PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
   }
   return pnl;
}

bool CloseAllEaPositions(const string reason)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!IsOwnPosition()) continue;
      if(!g_trade.PositionClose(ticket))
         PrintFormat("[AuLab LdnNy] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab LdnNy] Closed #%I64u (%s)", ticket, reason);
   }
   double ep; ulong pid;
   return (GetEaPosition(ep, pid) == 0);
}

bool OpenOrder(const int dir, const string tag)
{
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
      return false;
   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   MqlTradeRequest req; MqlTradeCheckResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL; req.symbol = _Symbol; req.volume = InpLots; req.type = otype;
   req.price = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   req.magic = InpMagicNumber; req.deviation = InpSlippagePoints; req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   { PrintFormat("[AuLab LdnNy] OrderCheck blocked: %u (%s)", res.retcode, res.comment); return false; }

   bool sent = (dir > 0) ? g_trade.Buy(InpLots, _Symbol, 0, 0, 0, tag) : g_trade.Sell(InpLots, _Symbol, 0, 0, 0, tag);
   if(!sent) return false;
   uint rc = g_trade.ResultRetcode();
   return (rc == TRADE_RETCODE_DONE || rc == TRADE_RETCODE_DONE_PARTIAL || rc == TRADE_RETCODE_PLACED);
}

void SyncHardStop(const int posSign, const double rawSl)
{
   if(!InpBrokerHardStop || posSign == 0 || rawSl <= 0.0) return;
   double tick = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double pt   = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   int digits  = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   double sl   = (tick > 0) ? NormalizeDouble(MathRound(rawSl / tick) * tick, digits) : NormalizeDouble(rawSl, digits);
   double minD = MathMax((double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * pt, pt);
   double ref  = (posSign > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_BID) : SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   if((posSign > 0 && sl >= ref - minD) || (posSign < 0 && sl <= ref + minD)) return;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong t = PositionGetTicket(i);
      if(t == 0 || !PositionSelectByTicket(t)) continue;
      if(!IsOwnPosition()) continue;
      double curSL = PositionGetDouble(POSITION_SL), curTP = PositionGetDouble(POSITION_TP);
      if(MathAbs(curSL - sl) <= pt * 2.0) continue;
      g_trade.PositionModify(t, sl, curTP);
   }
}

bool RecomputeIndicators()
{
   int look = MathMax(380, InpMacroEma * 3);
   MqlRates rates[];
   ArraySetAsSeries(rates, false);
   int copied = CopyRates(_Symbol, InpTimeframe, 1, look, rates);
   int minNeed = MathMax(InpMacroEma + InpSlopeBars, MathMax(InpBreakoutPeriod, InpAtrPeriod)) + 5;
   if(copied < minNeed) return false;

   double atr = 0.0;
   double alphaM = 2.0 / (InpMacroEma + 1.0);
   double emaArr[];
   ArrayResize(emaArr, copied);
   emaArr[0] = rates[0].close;

   for(int i = 1; i < copied; i++)
   {
      double tr = MathMax(rates[i].high - rates[i].low,
                  MathMax(MathAbs(rates[i].high - rates[i - 1].close),
                          MathAbs(rates[i].low  - rates[i - 1].close)));
      if(i < InpAtrPeriod) atr += tr;
      else if(i == InpAtrPeriod) atr = (atr + tr) / (double)InpAtrPeriod;
      else atr = (atr * (InpAtrPeriod - 1.0) + tr) / (double)InpAtrPeriod;

      emaArr[i] = alphaM * rates[i].close + (1.0 - alphaM) * emaArr[i - 1];
   }

   double hh = -1e9, ll = 1e9;
   for(int k = 1; k <= InpBreakoutPeriod; k++)
   {
      int idx = copied - 1 - k;
      if(rates[idx].high > hh) hh = rates[idx].high;
      if(rates[idx].low  < ll) ll = rates[idx].low;
   }

   g_atrVal    = atr;
   g_macroNow  = emaArr[copied - 1];
   g_macroPrev = emaArr[copied - 1 - InpSlopeBars];
   g_hhVal     = hh;
   g_llVal     = ll;
   g_indReady  = (atr > 1e-12 && hh > ll);
   return g_indReady;
}

string FormatCountdown(const datetime curBarOpen)
{
   if(curBarOpen <= 0) return "--:--";
   long rem = (long)(curBarOpen + PeriodSeconds(InpTimeframe)) - (long)TimeCurrent();
   if(rem < 0) rem = 0;
   return StringFormat("%02I64d:%02I64d", rem / 60, rem % 60);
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

void RenderHud(const int posSign, const double entryPx)
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;
   string pfx = HudPrefix();
   datetime bar0 = iTime(_Symbol, InpTimeframe, 0);
   string cd = FormatCountdown(bar0);
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   int curUtcHr = BarUtcHour(TimeCurrent());
   bool inSess = IsInSessionUtc(curUtcHr);
   bool isHedgeAcct = (AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING);
   string modeTag = (InpMagicNumber > 0) ? StringFormat("锁仓隔离 Magic:%I64u", InpMagicNumber) : (isHedgeAcct ? "⚠锁仓账Magic=0" : "净持仓模式");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx);
      Comment(StringFormat("AuLab 欧美时段 %s (%s) | %s | UTC %02d时(%s) | 现价: %.2f | %s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, curUtcHr, inSess ? "主力窗" : "休眠", bid, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Bg", 14, 24, 465, 174);
   UpsertHudLabel(pfx + "Title", 26, 32,
                  StringFormat("AuLab 欧美核心时段动量  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  clrWhite, 9, true);

   if(!g_indReady)
   {
      UpsertHudLabel(pfx + "R1", 26, 58, "状态: 正在预热宏观 EMA 与突破通道...", clrGold, 9, true);
      UpsertHudLabel(pfx + "R2", 26, 82, StringFormat("当前UTC: %02d时  |  现价: %.2f  |  倒计时: %s", curUtcHr, bid, cd), clrSilver, 9);
      ChartRedraw(0);
      return;
   }

   string slopeStr = (g_macroNow > g_macroPrev) ? "斜率向上(偏多)" : ((g_macroNow < g_macroPrev) ? "斜率向下(偏空)" : "走平");
   string sessTxt = inSess
      ? StringFormat("时段状态: 欧美主力窗口中 (UTC %02d:xx | %s)", curUtcHr, slopeStr)
      : StringFormat("时段状态: 亚盘/非主力休眠 (UTC %02d:xx，仅管理已有持仓)", curUtcHr);
   UpsertHudLabel(pfx + "R1", 26, 56, sessTxt, inSess ? clrMediumSeaGreen : clrGold, 9, true);

   if(posSign != 0)
   {
      double pnl = GetFloatingPnl();
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("持仓: %s %.2f手 @ %.2f  |  浮盈: %+.2f USD",
                                  posSign > 0 ? "多单" : "空单", InpLots, entryPx, pnl),
                     pnl >= 0 ? clrMediumSeaGreen : clrTomato, 9, true);
      UpsertHudLabel(pfx + "R4", 26, 122,
                     StringFormat("吊灯保护: %.2f (极值 %.2f | 距现价 %.2f)",
                                  g_stopPx, g_peakFav, MathAbs(bid - g_stopPx)),
                     clrOrange, 9);
   }
   else
   {
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("持仓: 空仓待机  |  现价: %.2f (宏观 EMA%d=%.2f)", bid, InpMacroEma, g_macroNow),
                     clrGainsboro, 9);
      UpsertHudLabel(pfx + "R4", 26, 122,
                     StringFormat("初始止损: %.1f ATR  |  吊灯追踪: %.1f ATR  |  ATR(%d): %.2f",
                                  InpStopAtr, InpTrailAtr, InpAtrPeriod, g_atrVal),
                     clrDeepSkyBlue, 9);
   }

   UpsertHudLabel(pfx + "R3", 26, 100,
                  StringFormat("突破区间(%d): [%.2f ~ %.2f]  |  窗口: UTC %02d:00~%02d:59 (偏移%+dh)",
                               InpBreakoutPeriod, g_llVal, g_hhVal, InpStartHourUtc, InpEndHourUtc, InpBrokerUtcOffsetHours),
                  clrLightSteelBlue, 9);
   UpsertHudLabel(pfx + "R5", 26, 144,
                  StringFormat("点差: %d/%d  |  K线倒计时: %s  |  手数: %.2f",
                               spread, InpMaxSpreadPoints, cd, InpLots),
                  (InpMaxSpreadPoints > 0 && spread > InpMaxSpreadPoints) ? clrTomato : clrSilver, 9);
   ChartRedraw(0);
}

int OnInit()
{
   g_fillingMode = ResolveFillingMode();
   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   double ep; ulong pid;
   int curSign = GetEaPosition(ep, pid);
   g_lastPosSign = curSign; g_posIdent = pid; g_entryPx = ep;
   if(GlobalVariableCheck(GvKey("PosId")) && (ulong)GlobalVariableGet(GvKey("PosId")) == pid && curSign != 0)
   {
      g_peakFav = GlobalVariableGet(GvKey("PeakFav"));
      g_stopPx  = GlobalVariableGet(GvKey("StopPx"));
   }
   else if(curSign != 0)
   {
      g_peakFav = ep;
      g_stopPx  = (curSign > 0) ? (ep - 25.0) : (ep + 25.0);
   }

   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   RecomputeIndicators();
   g_initialized = true;
   SaveState();
   RenderHud(curSign, ep);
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
      g_pendingExit = false; g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0; g_stopPx = 0;
      SaveState();
      return;
   }

   datetime barTime = iTime(_Symbol, InpTimeframe, 1);
   if(barTime <= 0 || barTime == g_lastBarTime)
   {
      datetime nowTs = TimeCurrent();
      if(nowTs != g_lastCommentTs)
      {
         g_lastCommentTs = nowTs;
         double ep; ulong pid;
         int cs = GetEaPosition(ep, pid);
         RenderHud(cs, ep);
      }
      return;
   }

   if(!RecomputeIndicators()) return;
   g_lastBarTime = barTime;

   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
   double closePx = iClose(_Symbol, InpTimeframe, 1);

   double ep; ulong pid;
   int posSign = GetEaPosition(ep, pid);
   if(posSign != g_lastPosSign || (pid != 0 && pid != g_posIdent))
   {
      g_lastPosSign = posSign; g_posIdent = pid; g_entryPx = ep;
      if(posSign > 0) { g_peakFav = MathMax(ep, highPx); g_stopPx = ep - InpStopAtr * g_atrVal; }
      else if(posSign < 0) { g_peakFav = MathMin(ep, lowPx); g_stopPx = ep + InpStopAtr * g_atrVal; }
      else { g_peakFav = 0.0; g_stopPx = 0.0; }
   }

   // 1. Monotonic hard stop + Chandelier trail exit (active 24h)
   if(posSign > 0 && g_stopPx > 0.0)
   {
      if(closePx <= g_stopPx || lowPx <= g_stopPx)
      {
         if(!CloseAllEaPositions("ldnny_long_stop")) g_pendingExit = true;
         else { g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0; g_stopPx = 0; }
         SaveState(); RenderHud(g_lastPosSign, g_entryPx); return;
      }
      g_peakFav = MathMax(g_peakFav, highPx);
      g_stopPx  = MathMax(g_stopPx, g_peakFav - InpTrailAtr * g_atrVal);
      SyncHardStop(1, g_stopPx);
   }
   else if(posSign < 0 && g_stopPx > 0.0)
   {
      if(closePx >= g_stopPx || highPx >= g_stopPx)
      {
         if(!CloseAllEaPositions("ldnny_short_stop")) g_pendingExit = true;
         else { g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0; g_stopPx = 0; }
         SaveState(); RenderHud(g_lastPosSign, g_entryPx); return;
      }
      g_peakFav = MathMin(g_peakFav, lowPx);
      g_stopPx  = MathMin(g_stopPx, g_peakFav + InpTrailAtr * g_atrVal);
      SyncHardStop(-1, g_stopPx);
   }

   // 2. London-NY core session entry only
   int barUtcHr = BarUtcHour(barTime);
   if(IsInSessionUtc(barUtcHr))
   {
      bool goLong  = (closePx > g_hhVal && closePx > g_macroNow && g_macroNow > g_macroPrev);
      bool goShort = (closePx < g_llVal && closePx < g_macroNow && g_macroNow < g_macroPrev);

      if(goLong && posSign <= 0)
      {
         if(posSign < 0 && !CloseAllEaPositions("ldnny_flip_long")) { g_pendingExit = true; SaveState(); RenderHud(posSign, ep); return; }
         if(OpenOrder(1, "AuLab_LdnNy_Long"))
         {
            g_lastPosSign = GetEaPosition(g_entryPx, g_posIdent);
            double refE = (g_entryPx > 0) ? g_entryPx : closePx;
            g_peakFav = MathMax(refE, highPx); g_stopPx = refE - InpStopAtr * g_atrVal;
         }
      }
      else if(goShort && posSign >= 0)
      {
         if(posSign > 0 && !CloseAllEaPositions("ldnny_flip_short")) { g_pendingExit = true; SaveState(); RenderHud(posSign, ep); return; }
         if(OpenOrder(-1, "AuLab_LdnNy_Short"))
         {
            g_lastPosSign = GetEaPosition(g_entryPx, g_posIdent);
            double refE = (g_entryPx > 0) ? g_entryPx : closePx;
            g_peakFav = MathMin(refE, lowPx); g_stopPx = refE + InpStopAtr * g_atrVal;
         }
      }
   }

   SaveState();
   RenderHud(g_lastPosSign, g_entryPx);
}
//+------------------------------------------------------------------+
