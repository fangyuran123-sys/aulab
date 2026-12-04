//+------------------------------------------------------------------+
//|                                     AuLab_VortexVol_XAU_1h.mq5   |
//|     1:1 port of AuLab builtin_vortex_vol_expansion (1h default)  |
//|   Vortex VI+/VI- Expansion + Macro EMA + ATR Chandelier (7/7Yr)  |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "Vortex 涡流 + 波动率扩张 (1h · 7/7年全正 · 支持锁仓Magic隔离 / 净持仓双模式 + 暗色HUD)"

#include <Trade/Trade.mqh>

//--- Input parameters (1:1 AuLab builtin_vortex_vol_expansion)
input double          InpLots                  = 0.04;         // 固定下单手数
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input int             InpVortexPeriod          = 28;           // Vortex 周期
input double          InpViDiff                = 0.12;         // VI+/VI- 最小净差值
input int             InpMacroEma              = 150;          // 宏观趋势 EMA
input int             InpAtrFast               = 14;           // 短周期 Wilder ATR
input int             InpAtrSlow               = 48;           // 长周期 Wilder ATR
input double          InpVolExpMin             = 0.85;         // 波动率扩张下限 (ATR快/慢)
input double          InpStopAtr               = 2.5;          // 初始止损 ATR 倍数
input double          InpTrailAtr              = 5.5;          // 吊灯追踪 ATR 倍数
input ulong           InpMagicNumber           = 202606;       // EA Magic号 (0=净持仓全仓; >0=锁仓按Magic隔离)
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

double                  g_viPlusNow      = 0.0;
double                  g_viMinusNow     = 0.0;
double                  g_viPlusPrev     = 0.0;
double                  g_viMinusPrev    = 0.0;
double                  g_macroEma       = 0.0;
double                  g_atrFast        = 0.0;
double                  g_atrSlow        = 0.0;

int                     g_lastPosSign    = 0;
ulong                   g_posIdent       = 0;
double                  g_entryPx        = 0.0;
double                  g_peakFav        = 0.0;
double                  g_stopPx         = 0.0;

string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_Vortex_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

string HudPrefix()
{
   return StringFormat("AuLabVortex_%I64u_", InpMagicNumber);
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
         PrintFormat("[AuLab Vortex] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab Vortex] Closed #%I64u (%s)", ticket, reason);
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
   { PrintFormat("[AuLab Vortex] OrderCheck blocked: %u (%s)", res.retcode, res.comment); return false; }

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
   int look = MathMax(450, InpMacroEma * 3);
   MqlRates rates[];
   ArraySetAsSeries(rates, false);
   int copied = CopyRates(_Symbol, InpTimeframe, 1, look, rates);
   int minNeed = MathMax(InpMacroEma, MathMax(InpAtrSlow, InpVortexPeriod)) + 5;
   if(copied < minNeed) return false;

   double atrF = 0.0, atrS = 0.0;
   double alphaM = 2.0 / (InpMacroEma + 1.0);
   double macroE = rates[0].close;

   for(int i = 1; i < copied; i++)
   {
      double tr = MathMax(rates[i].high - rates[i].low,
                  MathMax(MathAbs(rates[i].high - rates[i - 1].close),
                          MathAbs(rates[i].low  - rates[i - 1].close)));
      if(i < InpAtrFast) atrF += tr;
      else if(i == InpAtrFast) atrF = (atrF + tr) / (double)InpAtrFast;
      else atrF = (atrF * (InpAtrFast - 1.0) + tr) / (double)InpAtrFast;

      if(i < InpAtrSlow) atrS += tr;
      else if(i == InpAtrSlow) atrS = (atrS + tr) / (double)InpAtrSlow;
      else atrS = (atrS * (InpAtrSlow - 1.0) + tr) / (double)InpAtrSlow;

      macroE = alphaM * rates[i].close + (1.0 - alphaM) * macroE;
   }

   // Vortex at bar 1 (idx = copied-1) and bar 2 (idx = copied-2)
   double sumVpNow = 0.0, sumVmNow = 0.0, sumTrNow = 0.0;
   double sumVpPrv = 0.0, sumVmPrv = 0.0, sumTrPrv = 0.0;
   int endNow = copied - 1;
   int endPrv = copied - 2;
   for(int k = 0; k < InpVortexPeriod; k++)
   {
      int i1 = endNow - k;
      sumVpNow += MathAbs(rates[i1].high - rates[i1 - 1].low);
      sumVmNow += MathAbs(rates[i1].low  - rates[i1 - 1].high);
      sumTrNow += MathMax(rates[i1].high - rates[i1].low,
                  MathMax(MathAbs(rates[i1].high - rates[i1 - 1].close),
                          MathAbs(rates[i1].low  - rates[i1 - 1].close)));

      int i2 = endPrv - k;
      sumVpPrv += MathAbs(rates[i2].high - rates[i2 - 1].low);
      sumVmPrv += MathAbs(rates[i2].low  - rates[i2 - 1].high);
      sumTrPrv += MathMax(rates[i2].high - rates[i2].low,
                  MathMax(MathAbs(rates[i2].high - rates[i2 - 1].close),
                          MathAbs(rates[i2].low  - rates[i2 - 1].close)));
   }

   g_viPlusNow   = sumVpNow / MathMax(sumTrNow, 1e-9);
   g_viMinusNow  = sumVmNow / MathMax(sumTrNow, 1e-9);
   g_viPlusPrev  = sumVpPrv / MathMax(sumTrPrv, 1e-9);
   g_viMinusPrev = sumVmPrv / MathMax(sumTrPrv, 1e-9);
   g_macroEma    = macroE;
   g_atrFast     = atrF;
   g_atrSlow     = atrS;
   g_indReady    = (atrF > 1e-12 && atrS > 1e-12);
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
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   bool isHedgeAcct = (AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING);
   string modeTag = (InpMagicNumber > 0) ? StringFormat("锁仓隔离 Magic:%I64u", InpMagicNumber) : (isHedgeAcct ? "⚠锁仓账Magic=0" : "净持仓模式");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx);
      Comment(StringFormat("AuLab Vortex %s (%s) | %s | VI+=%.2f VI-=%.2f | 现价: %.2f | %s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, g_viPlusNow, g_viMinusNow, bid, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Bg", 14, 24, 465, 174);
   UpsertHudLabel(pfx + "Title", 26, 32,
                  StringFormat("AuLab Vortex 涡流扩张  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  clrWhite, 9, true);

   if(!g_indReady)
   {
      UpsertHudLabel(pfx + "R1", 26, 58, "状态: 正在预热 Vortex 与宏观 EMA...", clrGold, 9, true);
      UpsertHudLabel(pfx + "R2", 26, 82, StringFormat("现价: %.2f  |  点差: %d/%d  |  倒计时: %s", bid, spread, InpMaxSpreadPoints, cd), clrSilver, 9);
      ChartRedraw(0);
      return;
   }

   double vr = g_atrFast / MathMax(g_atrSlow, 1e-9);
   bool volOk = (vr >= InpVolExpMin);
   double c1 = iClose(_Symbol, InpTimeframe, 1);
   string biasTxt = (c1 > g_macroEma)
      ? StringFormat("方向偏置: 多头区 (现价 > EMA%d=%.2f | 波动比 %.2f %s)", InpMacroEma, g_macroEma, vr, volOk ? "扩张" : "偏低")
      : StringFormat("方向偏置: 空头区 (现价 < EMA%d=%.2f | 波动比 %.2f %s)", InpMacroEma, g_macroEma, vr, volOk ? "扩张" : "偏低");
   UpsertHudLabel(pfx + "R1", 26, 56, biasTxt, (c1 > g_macroEma) ? clrMediumSeaGreen : clrTomato, 9, true);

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
                     StringFormat("持仓: 空仓待机  |  现价: %.2f (等待 |VI+ - VI-| > %.2f)", bid, InpViDiff),
                     clrGainsboro, 9);
      UpsertHudLabel(pfx + "R4", 26, 122,
                     StringFormat("初始止损: %.1f ATR  |  吊灯追踪: %.1f ATR  |  ATR快/慢: %.2f/%.2f",
                                  InpStopAtr, InpTrailAtr, g_atrFast, g_atrSlow),
                     clrDeepSkyBlue, 9);
   }

   UpsertHudLabel(pfx + "R3", 26, 100,
                  StringFormat("Vortex(%d): VI+=%.3f  |  VI-=%.3f  |  净差=%+.3f",
                               InpVortexPeriod, g_viPlusNow, g_viMinusNow, g_viPlusNow - g_viMinusNow),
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
      if(posSign > 0) { g_peakFav = MathMax(ep, highPx); g_stopPx = ep - InpStopAtr * g_atrFast; }
      else if(posSign < 0) { g_peakFav = MathMin(ep, lowPx); g_stopPx = ep + InpStopAtr * g_atrFast; }
      else { g_peakFav = 0.0; g_stopPx = 0.0; }
   }

   // 1. Monotonic hard stop + Chandelier trail exit
   if(posSign > 0 && g_stopPx > 0.0)
   {
      if(closePx <= g_stopPx || lowPx <= g_stopPx)
      {
         if(!CloseAllEaPositions("vortex_long_stop")) g_pendingExit = true;
         else { g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0; g_stopPx = 0; }
         SaveState(); RenderHud(g_lastPosSign, g_entryPx); return;
      }
      g_peakFav = MathMax(g_peakFav, highPx);
      g_stopPx  = MathMax(g_stopPx, g_peakFav - InpTrailAtr * g_atrFast);
      SyncHardStop(1, g_stopPx);
   }
   else if(posSign < 0 && g_stopPx > 0.0)
   {
      if(closePx >= g_stopPx || highPx >= g_stopPx)
      {
         if(!CloseAllEaPositions("vortex_short_stop")) g_pendingExit = true;
         else { g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0; g_stopPx = 0; }
         SaveState(); RenderHud(g_lastPosSign, g_entryPx); return;
      }
      g_peakFav = MathMin(g_peakFav, lowPx);
      g_stopPx  = MathMin(g_stopPx, g_peakFav + InpTrailAtr * g_atrFast);
      SyncHardStop(-1, g_stopPx);
   }

   // 2. Volatility expansion filter + Vortex crossover entry
   if(g_atrFast >= InpVolExpMin * g_atrSlow)
   {
      bool longCross  = ((g_viPlusNow - g_viMinusNow) > InpViDiff && (g_viPlusPrev - g_viMinusPrev) <= InpViDiff && closePx > g_macroEma);
      bool shortCross = ((g_viMinusNow - g_viPlusNow) > InpViDiff && (g_viMinusPrev - g_viPlusPrev) <= InpViDiff && closePx < g_macroEma);

      if(longCross && posSign <= 0)
      {
         if(posSign < 0 && !CloseAllEaPositions("vortex_flip_long")) { g_pendingExit = true; SaveState(); RenderHud(posSign, ep); return; }
         if(OpenOrder(1, "AuLab_Vortex_Long"))
         {
            g_lastPosSign = GetEaPosition(g_entryPx, g_posIdent);
            double refE = (g_entryPx > 0) ? g_entryPx : closePx;
            g_peakFav = MathMax(refE, highPx); g_stopPx = refE - InpStopAtr * g_atrFast;
         }
      }
      else if(shortCross && posSign >= 0)
      {
         if(posSign > 0 && !CloseAllEaPositions("vortex_flip_short")) { g_pendingExit = true; SaveState(); RenderHud(posSign, ep); return; }
         if(OpenOrder(-1, "AuLab_Vortex_Short"))
         {
            g_lastPosSign = GetEaPosition(g_entryPx, g_posIdent);
            double refE = (g_entryPx > 0) ? g_entryPx : closePx;
            g_peakFav = MathMin(refE, lowPx); g_stopPx = refE + InpStopAtr * g_atrFast;
         }
      }
   }

   SaveState();
   RenderHud(g_lastPosSign, g_entryPx);
}
//+------------------------------------------------------------------+
