//+------------------------------------------------------------------+
//|                                   AuLab_HawkesSweep_XAU_1h.mq5   |
//|      1:1 port of AuLab builtin_hawkes_exhaustion (1h default)    |
//|    Hawkes Self-Exciting Cascade Sweep + Structural Trail (PF2.25)|
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "Hawkes 自激发冲量扫损回踩 (1h · 支持锁仓Magic隔离 / 净持仓双模式 + 暗色HUD)"

#include <Trade/Trade.mqh>

//--- Input parameters (1:1 AuLab builtin_hawkes_exhaustion)
input double          InpLots                  = 0.04;         // 固定下单手数
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input int             InpEmaFast               = 15;           // 顺势快线 EMA
input int             InpEmaSlow               = 50;           // 顺势慢线 EMA (0=不限制)
input double          InpDecayHalfLife         = 4.0;          // Hawkes 衰减半衰期 (根)
input double          InpShockAtr              = 0.7;          // 单根激发门槛 (ATR)
input double          InpIntensityThr          = 1.1;          // 自激发累计强度门槛
input int             InpClusterWindow         = 4;            // 峰值后观察窗 (根)
input int             InpSwingLb               = 15;           // 流动性刺破回看根数
input double          InpWickRatio             = 0.0;          // 最小影线占比 (0=仅需收回)
input int             InpAtrPeriod             = 14;           // Wilder ATR 周期
input double          InpStopAtr               = 2.0;          // 结构硬止损 ATR 倍数
input double          InpTrailAtr              = 5.5;          // 吊灯追踪 ATR 倍数
input double          InpBeAtr                 = 0.0;          // 保本触发 ATR (0=禁用)
input double          InpTpAtr                 = 0.0;          // 固定止盈 ATR (0=禁用)
input int             InpMaxHoldBars           = 0;            // 最大持仓根数 (0=不限)
input ulong           InpMagicNumber           = 202603;       // EA Magic号 (0=净持仓全仓; >0=锁仓按Magic隔离)
input bool            InpBrokerHardStop        = false;        // false=按K线收盘触发出场(与回测一致); true=同步服务端硬止损
input int             InpMaxSpreadPoints       = 80;           // 实盘最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示图表暗色状态面板 (false=简洁文字)

//--- Global state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode       = ORDER_FILLING_FOK;
bool                    g_initialized       = false;
bool                    g_indReady          = false;
datetime                g_lastBarTime       = 0;
datetime                g_lastCommentTs     = 0;
bool                    g_pendingExit       = false;

double                  g_atrVal            = 0.0;
double                  g_emaFastVal        = 0.0;
double                  g_emaSlowVal        = 0.0;
double                  g_bullIntensity     = 0.0;
double                  g_bearIntensity     = 0.0;
datetime                g_lastBullSpikeTs   = 0;
datetime                g_lastBearSpikeTs   = 0;

int                     g_lastPosSign       = 0;
ulong                   g_posIdent          = 0;
double                  g_entryPx           = 0.0;
double                  g_slPx              = 0.0;
double                  g_tpPx              = 0.0;
double                  g_peakFav           = 0.0;
int                     g_barsHeld          = 0;

string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_Hawkes_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

string HudPrefix()
{
   return StringFormat("AuLabHawkes_%I64u_", InpMagicNumber);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("PosSign"),   (double)g_lastPosSign);
   GlobalVariableSet(GvKey("PosId"),     (double)g_posIdent);
   GlobalVariableSet(GvKey("EntryPx"),   g_entryPx);
   GlobalVariableSet(GvKey("SlPx"),      g_slPx);
   GlobalVariableSet(GvKey("TpPx"),      g_tpPx);
   GlobalVariableSet(GvKey("PeakFav"),   g_peakFav);
   GlobalVariableSet(GvKey("BarsHeld"),  (double)g_barsHeld);
   GlobalVariableSet(GvKey("PendingEx"), g_pendingExit ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("BullSpkTs"), (double)g_lastBullSpikeTs);
   GlobalVariableSet(GvKey("BearSpkTs"), (double)g_lastBearSpikeTs);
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
         PrintFormat("[AuLab Hawkes] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab Hawkes] Closed #%I64u (%s)", ticket, reason);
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
   { PrintFormat("[AuLab Hawkes] OrderCheck blocked: %u (%s)", res.retcode, res.comment); return false; }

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
   int look = MathMax(320, MathMax(InpEmaSlow * 4, InpAtrPeriod * 10));
   MqlRates rates[];
   ArraySetAsSeries(rates, false);
   int copied = CopyRates(_Symbol, InpTimeframe, 1, look, rates);
   int minNeed = MathMax(InpAtrPeriod, MathMax(InpEmaSlow, InpSwingLb)) + 5;
   if(copied < minNeed) return false;

   double decay = MathExp(-MathLog(2.0) / MathMax(0.5, InpDecayHalfLife));
   double atr = 0.0;
   double bullI = 0.0, bearI = 0.0;
   double af = 2.0 / (MathMax(2, InpEmaFast) + 1.0);
   double as = (InpEmaSlow > 0) ? (2.0 / (InpEmaSlow + 1.0)) : 1.0;
   double ef = rates[0].close, es = rates[0].close;

   for(int i = 1; i < copied; i++)
   {
      double tr = MathMax(rates[i].high - rates[i].low,
                  MathMax(MathAbs(rates[i].high - rates[i - 1].close),
                          MathAbs(rates[i].low  - rates[i - 1].close)));
      if(i < InpAtrPeriod)
         atr += tr;
      else if(i == InpAtrPeriod)
         atr = (atr + tr) / (double)InpAtrPeriod;
      else
         atr = (atr * (InpAtrPeriod - 1.0) + tr) / (double)InpAtrPeriod;

      ef = af * rates[i].close + (1.0 - af) * ef;
      if(InpEmaSlow > 0) es = as * rates[i].close + (1.0 - as) * es;

      if(i >= InpAtrPeriod && atr > 1e-12)
      {
         double barRange = MathMax(0.0, rates[i].high - rates[i].low) / atr;
         double netMove  = (rates[i].close - rates[i - 1].close) / atr;
         double bodyMove = (rates[i].close - rates[i].open) / atr;
         double upImp    = MathMax(0.0, MathMax(netMove, bodyMove));
         double dnImp    = MathMax(0.0, MathMax(-netMove, -bodyMove));
         double upShock  = MathMax(0.0, upImp + 0.30 * MathMax(0.0, barRange - InpShockAtr) - 0.50 * InpShockAtr);
         double dnShock  = MathMax(0.0, dnImp + 0.30 * MathMax(0.0, barRange - InpShockAtr) - 0.50 * InpShockAtr);
         bullI = decay * bullI + upShock;
         bearI = decay * bearI + dnShock;
      }
   }

   g_atrVal        = atr;
   g_emaFastVal    = ef;
   g_emaSlowVal    = es;
   g_bullIntensity = bullI;
   g_bearIntensity = bearI;
   g_indReady      = (atr > 1e-12);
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
      Comment(StringFormat("AuLab Hawkes %s (%s) | %s | I+=%.2f I-=%.2f | 现价: %.2f | %s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, g_bullIntensity, g_bearIntensity, bid, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Bg", 14, 24, 465, 174);
   UpsertHudLabel(pfx + "Title", 26, 32,
                  StringFormat("AuLab Hawkes 自激发扫损  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  clrWhite, 9, true);

   if(!g_indReady)
   {
      UpsertHudLabel(pfx + "R1", 26, 58, "状态: 正在预热 Hawkes 强度与 ATR...", clrGold, 9, true);
      UpsertHudLabel(pfx + "R2", 26, 82, StringFormat("现价: %.2f  |  点差: %d/%d  |  倒计时: %s", bid, spread, InpMaxSpreadPoints, cd), clrSilver, 9);
      ChartRedraw(0);
      return;
   }

   double c1 = iClose(_Symbol, InpTimeframe, 1);
   int bias = (InpEmaSlow <= 0) ? 0 : ((g_emaFastVal > g_emaSlowVal && c1 > g_emaSlowVal) ? 1 : ((g_emaFastVal < g_emaSlowVal && c1 < g_emaSlowVal) ? -1 : 0));
   string biasTxt = (bias > 0) ? StringFormat("方向偏置: 多头顺势 (EMA%d > EMA%d，等待急跌扫损收回)", InpEmaFast, InpEmaSlow)
                  : ((bias < 0) ? StringFormat("方向偏置: 空头顺势 (EMA%d < EMA%d，等待急涨扫损收回)", InpEmaFast, InpEmaSlow)
                                : "方向偏置: 中性观望 (均线未对齐，暂停开仓)");
   UpsertHudLabel(pfx + "R1", 26, 56, biasTxt, (bias > 0) ? clrMediumSeaGreen : ((bias < 0) ? clrTomato : clrLightSteelBlue), 9, true);

   if(posSign != 0)
   {
      double pnl = GetFloatingPnl();
      double stopPx = (posSign > 0) ? MathMax(g_slPx, g_peakFav - g_atrVal * InpTrailAtr)
                                    : MathMin(g_slPx, g_peakFav + g_atrVal * InpTrailAtr);
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("持仓: %s %.2f手 @ %.2f  |  浮盈: %+.2f USD",
                                  posSign > 0 ? "多单" : "空单", InpLots, entryPx, pnl),
                     pnl >= 0 ? clrMediumSeaGreen : clrTomato, 9, true);
      UpsertHudLabel(pfx + "R4", 26, 122,
                     StringFormat("吊灯保护: %.2f (距现价 %.2f)  |  持仓: %d根",
                                  stopPx, MathAbs(bid - stopPx), g_barsHeld),
                     clrOrange, 9);
   }
   else
   {
      double hiBuf[], loBuf[];
      double swHi = 0.0, swLo = 0.0;
      if(CopyHigh(_Symbol, InpTimeframe, 2, InpSwingLb, hiBuf) == InpSwingLb &&
         CopyLow(_Symbol, InpTimeframe, 2, InpSwingLb, loBuf) == InpSwingLb)
      { swHi = hiBuf[ArrayMaximum(hiBuf)]; swLo = loBuf[ArrayMinimum(loBuf)]; }
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("持仓: 空仓待机  |  现价: %.2f (刺破区间 %.2f ~ %.2f)", bid, swLo, swHi),
                     clrGainsboro, 9);
      UpsertHudLabel(pfx + "R4", 26, 122,
                     StringFormat("EMA(%d/%d): %.2f / %.2f  |  止损/吊灯: %.1f / %.1f ATR",
                                  InpEmaFast, InpEmaSlow, g_emaFastVal, g_emaSlowVal, InpStopAtr, InpTrailAtr),
                     clrDeepSkyBlue, 9);
   }

   UpsertHudLabel(pfx + "R3", 26, 100,
                  StringFormat("Hawkes强度: 涨冲击 I+=%.2f  |  跌冲击 I-=%.2f (门槛 %.2f)  |  ATR: %.2f",
                               g_bullIntensity, g_bearIntensity, InpIntensityThr, g_atrVal),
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
      g_slPx      = GlobalVariableGet(GvKey("SlPx"));
      g_tpPx      = GlobalVariableGet(GvKey("TpPx"));
      g_peakFav   = GlobalVariableGet(GvKey("PeakFav"));
      g_barsHeld  = (int)GlobalVariableGet(GvKey("BarsHeld"));
   }
   else if(curSign != 0)
   {
      g_peakFav = ep;
      g_slPx    = (curSign > 0) ? (ep - 20.0) : (ep + 20.0);
   }
   if(GlobalVariableCheck(GvKey("BullSpkTs"))) g_lastBullSpikeTs = (datetime)GlobalVariableGet(GvKey("BullSpkTs"));
   if(GlobalVariableCheck(GvKey("BearSpkTs"))) g_lastBearSpikeTs = (datetime)GlobalVariableGet(GvKey("BearSpkTs"));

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
      g_pendingExit = false; g_lastPosSign = 0; g_posIdent = 0; g_slPx = 0; g_tpPx = 0; g_peakFav = 0; g_barsHeld = 0;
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

   double openPx  = iOpen(_Symbol, InpTimeframe, 1);
   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
   double closePx = iClose(_Symbol, InpTimeframe, 1);

   double ep; ulong pid;
   int posSign = GetEaPosition(ep, pid);
   if(posSign != g_lastPosSign || (pid != 0 && pid != g_posIdent))
   {
      g_lastPosSign = posSign; g_posIdent = pid; g_entryPx = ep;
      if(posSign != 0)
      {
         g_peakFav = (posSign > 0) ? MathMax(ep, highPx) : MathMin(ep, lowPx);
         if(g_slPx <= 0.0) g_slPx = (posSign > 0) ? (ep - InpStopAtr * g_atrVal) : (ep + InpStopAtr * g_atrVal);
         g_barsHeld = 0;
      }
      else
      {
         g_slPx = 0.0; g_tpPx = 0.0; g_peakFav = 0.0; g_barsHeld = 0;
      }
   }

   // 1. Manage existing position
   if(posSign != 0)
   {
      g_barsHeld++;
      double stopPx = 0.0;
      bool exitNow = false;
      string exitTag = "";
      if(posSign > 0)
      {
         g_peakFav = MathMax(g_peakFav, highPx);
         stopPx = MathMax(g_slPx, g_peakFav - g_atrVal * InpTrailAtr);
         if(InpBeAtr > 0 && (g_peakFav - g_entryPx) >= g_atrVal * InpBeAtr) stopPx = MathMax(stopPx, g_entryPx);
         if(closePx <= stopPx) { exitNow = true; exitTag = "hawkes_long_sl"; }
         else if(InpTpAtr > 0 && g_tpPx > 0 && closePx >= g_tpPx) { exitNow = true; exitTag = "hawkes_long_tp"; }
      }
      else
      {
         g_peakFav = MathMin(g_peakFav, lowPx);
         stopPx = MathMin(g_slPx, g_peakFav + g_atrVal * InpTrailAtr);
         if(InpBeAtr > 0 && (g_entryPx - g_peakFav) >= g_atrVal * InpBeAtr) stopPx = MathMin(stopPx, g_entryPx);
         if(closePx >= stopPx) { exitNow = true; exitTag = "hawkes_short_sl"; }
         else if(InpTpAtr > 0 && g_tpPx > 0 && closePx <= g_tpPx) { exitNow = true; exitTag = "hawkes_short_tp"; }
      }
      if(!exitNow && InpMaxHoldBars > 0 && g_barsHeld >= InpMaxHoldBars)
      { exitNow = true; exitTag = "hawkes_time_exit"; }

      if(exitNow)
      {
         if(!CloseAllEaPositions(exitTag)) g_pendingExit = true;
         else { g_lastPosSign = 0; g_posIdent = 0; g_slPx = 0; g_tpPx = 0; g_peakFav = 0; g_barsHeld = 0; }
      }
      else
      {
         SyncHardStop(posSign, stopPx);
      }
      SaveState();
      RenderHud(g_lastPosSign, g_entryPx);
      return;
   }

   // 2. Track Hawkes spike bars
   if(g_bearIntensity >= InpIntensityThr) g_lastBearSpikeTs = barTime;
   if(g_bullIntensity >= InpIntensityThr) g_lastBullSpikeTs = barTime;

   int bearAge = (g_lastBearSpikeTs > 0) ? (iBarShift(_Symbol, InpTimeframe, g_lastBearSpikeTs, false) - 1) : 999;
   int bullAge = (g_lastBullSpikeTs > 0) ? (iBarShift(_Symbol, InpTimeframe, g_lastBullSpikeTs, false) - 1) : 999;
   bool bearRecent = (bearAge >= 0 && bearAge <= InpClusterWindow);
   bool bullRecent = (bullAge >= 0 && bullAge <= InpClusterWindow);

   double hiBuf[], loBuf[];
   if(CopyHigh(_Symbol, InpTimeframe, 2, InpSwingLb, hiBuf) != InpSwingLb ||
      CopyLow(_Symbol, InpTimeframe, 2, InpSwingLb, loBuf) != InpSwingLb)
   { SaveState(); RenderHud(0, 0.0); return; }

   double prevHi = hiBuf[ArrayMaximum(hiBuf)];
   double prevLo = loBuf[ArrayMinimum(loBuf)];
   double rng = MathMax(1e-9, highPx - lowPx);
   double lowerWick = MathMin(openPx, closePx) - lowPx;
   double upperWick = highPx - MathMax(openPx, closePx);

   bool longReject  = (lowPx < prevLo && closePx > openPx && (InpWickRatio <= 0 || lowerWick >= InpWickRatio * rng));
   bool shortReject = (highPx > prevHi && closePx < openPx && (InpWickRatio <= 0 || upperWick >= InpWickRatio * rng));

   bool allowLong  = (InpEmaSlow <= 0) ? true : (g_emaFastVal > g_emaSlowVal && closePx > g_emaSlowVal);
   bool allowShort = (InpEmaSlow <= 0) ? true : (g_emaFastVal < g_emaSlowVal && closePx < g_emaSlowVal);

   if(bearRecent && longReject && allowLong)
   {
      g_slPx = lowPx - InpStopAtr * g_atrVal;
      g_tpPx = (InpTpAtr > 0) ? (closePx + InpTpAtr * g_atrVal) : 0.0;
      if(OpenOrder(1, "AuLab_Hawkes_Long"))
      {
         g_lastBearSpikeTs = 0;
         g_lastPosSign = GetEaPosition(g_entryPx, g_posIdent);
         g_peakFav = MathMax(g_entryPx > 0 ? g_entryPx : closePx, highPx);
         g_barsHeld = 0;
      }
   }
   else if(bullRecent && shortReject && allowShort)
   {
      g_slPx = highPx + InpStopAtr * g_atrVal;
      g_tpPx = (InpTpAtr > 0) ? (closePx - InpTpAtr * g_atrVal) : 0.0;
      if(OpenOrder(-1, "AuLab_Hawkes_Short"))
      {
         g_lastBullSpikeTs = 0;
         g_lastPosSign = GetEaPosition(g_entryPx, g_posIdent);
         g_peakFav = MathMin(g_entryPx > 0 ? g_entryPx : closePx, lowPx);
         g_barsHeld = 0;
      }
   }

   SaveState();
   RenderHud(g_lastPosSign, g_entryPx);
}
//+------------------------------------------------------------------+
