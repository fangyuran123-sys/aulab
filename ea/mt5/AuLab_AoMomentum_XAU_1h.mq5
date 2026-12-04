//+------------------------------------------------------------------+
//|                                  AuLab_AoMomentum_XAU_1h.mq5     |
//|   1:1 port of AuLab builtin_awesome_oscillator_trend             |
//|   AO(5,34) 零轴突破 + EMA(150) 宏观顺势过滤 + ATR 动态风险定仓    |
//|   + 2.5 ATR 初始保护 / 4.5 ATR 吊灯追踪 + 暗色 HUD + Magic 隔离   |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "AuLab AO 零轴动量 (总榜第1 · AO(5,34)+EMA150 + ATR动态定仓 + 4.5ATR吊灯 + 暗色HUD + Magic隔离)"

#include <Trade/Trade.mqh>

//--- 仓位与周期设置
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input bool            InpUseAtrSizing          = true;         // true=按ATR动态风险定仓(复利激进); false=固定手数
input double          InpRiskPctPerAtr         = 0.25;         // 每1倍ATR风险占净值(%) (原版默认 0.25%)
input double          InpFixedLots             = 0.04;         // 固定下单手数 (仅关闭动态定仓时生效)
input double          InpMaxLots               = 1.00;         // 单笔动态下单最大手数上限

//--- AO 与风控参数 (1:1 builtin_awesome_oscillator_trend)
input int             InpAoFast                = 5;            // AO 快线 SMA 周期 (中价 (H+L)/2)
input int             InpAoSlow                = 34;           // AO 慢线 SMA 周期 (中价 (H+L)/2)
input int             InpMacroEma              = 150;          // 宏观方向过滤 EMA 周期
input int             InpAtrPeriod             = 14;           // Wilder ATR 周期
input double          InpInitStopMult          = 2.5;          // 开仓初始止损 ATR 倍数
input double          InpTrailMult             = 4.5;          // 持仓吊灯追踪 ATR 倍数

//--- 实盘执行、账户隔离与图表看板
input ulong           InpMagicNumber           = 202614;       // EA Magic号 (0=Netting全仓; >0=锁仓Magic隔离)
input bool            InpBrokerHardStop        = false;        // false=收盘触发吊灯(与回测一致); true=同步服务端SL
input int             InpMaxSpreadPoints       = 80;           // 最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示左上角暗色中文状态看板 (HUD)
input bool            InpShowStopLine          = true;         // 在图表绘制当前止损水平线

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
double                  g_stopPx         = 0.0;
bool                    g_pendingExit    = false;

//--- Indicator state
bool                    g_indReady       = false;
datetime                g_indLastBar     = 0;
double                  g_atr            = 0.0;
double                  g_ema            = 0.0;
double                  g_ao             = 0.0;
double                  g_prevAo         = 0.0;

//+------------------------------------------------------------------+
//| State persistence                                                |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_AOMom_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("PosIdent"),  (double)g_posIdent);
   GlobalVariableSet(GvKey("LastSign"),  (double)g_lastPosSign);
   GlobalVariableSet(GvKey("EntryPx"),   g_entryPx);
   GlobalVariableSet(GvKey("PeakHigh"),  g_peakHigh);
   GlobalVariableSet(GvKey("TroughLow"), g_troughLow);
   GlobalVariableSet(GvKey("StopPx"),    g_stopPx);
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
//| Exact AO(5,34) + EMA(150) + Wilder ATR(14)                       |
//+------------------------------------------------------------------+
double ComputeAoAt(const double &highs[], const double &lows[], const int endIdx)
{
   double sFast = 0.0, sSlow = 0.0;
   for(int k = endIdx - InpAoFast + 1; k <= endIdx; k++)
      sFast += (highs[k] + lows[k]) * 0.5;
   for(int k = endIdx - InpAoSlow + 1; k <= endIdx; k++)
      sSlow += (highs[k] + lows[k]) * 0.5;
   return (sFast / (double)InpAoFast) - (sSlow / (double)InpAoSlow);
}

bool UpdateIndicators(const datetime barOpenTime)
{
   if(g_indReady && barOpenTime == g_indLastBar) return true;
   if(g_indReady && barOpenTime > g_indLastBar)
   {
      if(iTime(_Symbol, InpTimeframe, 2) != g_indLastBar) g_indReady = false;
   }

   int minP = MathMax(MathMax(InpAoSlow + 2, InpMacroEma + 2), InpAtrPeriod + 2);
   double emaAlpha = 2.0 / ((double)InpMacroEma + 1.0);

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

      // Seed Wilder ATR
      double trSum = 0.0;
      for(int i = 1; i <= InpAtrPeriod; i++)
         trSum += MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
      double atr = trSum / (double)InpAtrPeriod;
      for(int i = InpAtrPeriod + 1; i < count; i++)
      {
         double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
         atr = ((double)(InpAtrPeriod - 1) * atr + tr) / (double)InpAtrPeriod;
      }

      // Seed EMA(InpMacroEma) via initial SMA
      double emaSum = 0.0;
      for(int i = 0; i < InpMacroEma; i++) emaSum += closes[i];
      double ema = emaSum / (double)InpMacroEma;
      for(int i = InpMacroEma; i < count; i++)
         ema = emaAlpha * closes[i] + (1.0 - emaAlpha) * ema;

      g_atr        = atr;
      g_ema        = ema;
      g_prevAo     = ComputeAoAt(highs, lows, count - 2);
      g_ao         = ComputeAoAt(highs, lows, count - 1);
      g_indLastBar = times[count - 1];
      g_indReady   = true;
      return true;
   }

   int need = InpAoSlow + 2;
   double highs[], lows[], closes[];
   ArraySetAsSeries(highs, false); ArraySetAsSeries(lows, false); ArraySetAsSeries(closes, false);
   if(CopyHigh(_Symbol, InpTimeframe, 1, need, highs) != need ||
      CopyLow(_Symbol, InpTimeframe, 1, need, lows) != need ||
      CopyClose(_Symbol, InpTimeframe, 1, 2, closes) != 2)
      return false;

   double tr = MathMax(highs[need - 1] - lows[need - 1],
                       MathMax(MathAbs(highs[need - 1] - closes[0]), MathAbs(lows[need - 1] - closes[0])));
   g_atr    = ((double)(InpAtrPeriod - 1) * g_atr + tr) / (double)InpAtrPeriod;
   g_ema    = emaAlpha * closes[1] + (1.0 - emaAlpha) * g_ema;
   g_prevAo = ComputeAoAt(highs, lows, need - 2);
   g_ao     = ComputeAoAt(highs, lows, need - 1);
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
         PrintFormat("[AuLab AO] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab AO] Closed #%I64u (%s)", ticket, reason);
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

bool OpenDirection(const int dir, const double lots, const double initPeakOrTrough, const double initStop, const string tag)
{
   if(lots <= 0.0) return false;
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
   { PrintFormat("[AuLab AO] Spread %d > %d, skip %s", SymbolInfoInteger(_Symbol, SYMBOL_SPREAD), InpMaxSpreadPoints, tag); return false; }

   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   MqlTradeRequest req; MqlTradeCheckResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL; req.symbol = _Symbol; req.volume = lots; req.type = otype;
   req.price = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   req.magic = InpMagicNumber; req.deviation = InpSlippagePoints; req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   { PrintFormat("[AuLab AO] OrderCheck blocked: %u (%s)", res.retcode, res.comment); return false; }

   bool sent = (dir > 0) ? g_trade.Buy(lots, _Symbol, 0, 0, 0, tag) : g_trade.Sell(lots, _Symbol, 0, 0, 0, tag);
   if(!sent)
   { PrintFormat("[AuLab AO] Order failed: %u (%s)", g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription()); return false; }

   double ep; datetime eo; ulong pid;
   g_lastPosSign    = GetEaPosition(ep, eo, pid);
   g_posIdent       = pid;
   g_entryPx        = (ep > 0) ? ep : req.price;
   g_entryExactTime = (eo > 0) ? eo : TimeCurrent();
   g_entryBarTime   = BarOpenOf(g_entryExactTime);
   g_peakHigh       = (dir > 0) ? MathMax(g_entryPx, initPeakOrTrough) : g_entryPx;
   g_troughLow      = (dir < 0) ? MathMin(g_entryPx, initPeakOrTrough) : g_entryPx;
   g_stopPx         = initStop;
   if(g_stopPx > 0.0) SyncHardStop(dir, g_stopPx);
   return true;
}

//+------------------------------------------------------------------+
//| Dark HUD Dashboard & Stop Line                                   |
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
   return StringFormat("AuLabAO_%I64u_", InpMagicNumber);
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

void UpdateChartStopLine(const int posSign)
{
   string lineName = HudPrefix() + "TrailStop";
   if(!InpShowStopLine || posSign == 0 || g_stopPx <= 0.0)
   {
      if(ObjectFind(0, lineName) >= 0) ObjectDelete(0, lineName);
      return;
   }
   if(ObjectFind(0, lineName) < 0)
   {
      ObjectCreate(0, lineName, OBJ_HLINE, 0, 0, g_stopPx);
      ObjectSetInteger(0, lineName, OBJPROP_STYLE, STYLE_DASH);
      ObjectSetInteger(0, lineName, OBJPROP_WIDTH, 2);
      ObjectSetInteger(0, lineName, OBJPROP_SELECTABLE, false);
   }
   ObjectSetDouble(0, lineName, OBJPROP_PRICE, g_stopPx);
   ObjectSetInteger(0, lineName, OBJPROP_COLOR, posSign > 0 ? clrDodgerBlue : clrTomato);
   ObjectSetString(0, lineName, OBJPROP_TEXT, StringFormat("AO吊灯止损 %.2f", g_stopPx));
}

void RenderStatusDashboard()
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;

   double entryPx, curVol, floatPnl, brokerSl;
   datetime eo; ulong pid;
   int posSign = GetEaPositionEx(entryPx, eo, pid, curVol, floatPnl, brokerSl);
   UpdateChartStopLine(posSign);

   string pfx = HudPrefix();
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   bool isHedgeAcct = (AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING);
   string modeTag = (InpMagicNumber > 0) ? StringFormat("锁仓隔离 Magic:%I64u", InpMagicNumber) : (isHedgeAcct ? "⚠锁仓账Magic=0" : "净持仓模式");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx + "Hud_");
      Comment(StringFormat("AuLab AO动量 %s (%s) | %s | AO:%.2f | 现价:%.2f | 倒计时:%s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, g_ao, bid, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Hud_Bg", 14, 24, 480, 174);
   color titleClr = (InpMagicNumber == 0 && isHedgeAcct) ? clrOrangeRed : clrWhite;
   UpsertHudLabel(pfx + "Hud_Title", 26, 32,
                  StringFormat("AuLab AO 零轴动量 · 总榜#1  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  titleClr, 9, true);

   if(!g_indReady)
   {
      UpsertHudLabel(pfx + "Hud_R1", 26, 58, "状态: 正在预热历史 K 线与 AO(5,34)/EMA150...", clrGold, 9, true);
      UpsertHudLabel(pfx + "Hud_R2", 26, 82, StringFormat("持仓: %s  |  现价: %.2f", posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), bid), clrSilver, 9);
      UpsertHudLabel(pfx + "Hud_R3", 26, 106, StringFormat("点差: %d/%d  |  K线倒计时: %s", spread, InpMaxSpreadPoints, cd), clrSilver, 9);
      ChartRedraw(0);
      return;
   }

   bool macroLong = (bid > g_ema);
   string biasStr = macroLong
                    ? StringFormat("宏观多头偏置 (现价 > EMA%d %.2f，仅抓AO上穿零轴)", InpMacroEma, g_ema)
                    : StringFormat("宏观空头偏置 (现价 < EMA%d %.2f，仅抓AO下穿零轴)", InpMacroEma, g_ema);
   UpsertHudLabel(pfx + "Hud_R1", 26, 58, biasStr, macroLong ? clrLimeGreen : clrTomato, 9, true);

   if(posSign != 0)
   {
      color pnlClr = (floatPnl >= 0.0) ? clrLimeGreen : clrTomato;
      UpsertHudLabel(pfx + "Hud_R2", 26, 82,
                     StringFormat("持仓: %s %.2f手 @ %.2f  |  浮盈: %+.2f  |  吊灯止损: %.2f",
                                  posSign > 0 ? "多单" : "空单", curVol, entryPx, floatPnl, g_stopPx),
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
                  StringFormat("AO(%d,%d): %+.2f (前值 %+.2f)  |  EMA(%d): %.2f  |  ATR(%d): %.2f",
                               InpAoFast, InpAoSlow, g_ao, g_prevAo, InpMacroEma, g_ema, InpAtrPeriod, g_atr),
                  clrDeepSkyBlue, 9);

   string szTag = InpUseAtrSizing
                  ? StringFormat("ATR动态定仓(%.2f%%/ATR, 上限%.2f手)", InpRiskPctPerAtr, InpMaxLots)
                  : StringFormat("固定手数(%.2f手)", InpFixedLots);
   UpsertHudLabel(pfx + "Hud_R4", 26, 130,
                  StringFormat("仓位: %s  |  止损: 初始%.1f/吊灯%.1f ATR", szTag, InpInitStopMult, InpTrailMult),
                  clrSilver, 9);

   UpsertHudLabel(pfx + "Hud_R5", 26, 154,
                  StringFormat("点差: %d/%d  |  K线倒计时: %s  |  服务端SL: %s  |  Magic: %I64u",
                               spread, InpMaxSpreadPoints, cd, InpBrokerHardStop ? "开" : "关", InpMagicNumber),
                  clrDarkGray, 9);
   ChartRedraw(0);
}

//+------------------------------------------------------------------+
//| Lifecycle                                                        |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpAoFast < 2 || InpAoSlow <= InpAoFast || InpMacroEma < 10 || InpAtrPeriod < 2 ||
      InpInitStopMult <= 0.0 || InpTrailMult <= 0.0)
   { Alert("[AuLab AO] 参数无效，请检查 AO/EMA/ATR 参数。"); return INIT_PARAMETERS_INCORRECT; }
   if(!InpUseAtrSizing && !ValidateFixedLots(InpFixedLots))
   { Alert(StringFormat("[AuLab AO] %s 不支持固定 %.2f 手", _Symbol, InpFixedLots)); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   if(GlobalVariableCheck(GvKey("PosIdent")))  g_posIdent    = (ulong)GlobalVariableGet(GvKey("PosIdent"));
   if(GlobalVariableCheck(GvKey("PendingEx"))) g_pendingExit = (GlobalVariableGet(GvKey("PendingEx")) > 0.5);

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
      g_peakHigh       = ep;
      g_troughLow      = ep;
      g_stopPx         = (g_lastPosSign > 0) ? (ep - InpInitStopMult * g_atr) : (ep + InpInitStopMult * g_atr);
      if(savedPid == pid)
      {
         if(GlobalVariableCheck(GvKey("PeakHigh")))  g_peakHigh  = MathMax(g_peakHigh, GlobalVariableGet(GvKey("PeakHigh")));
         if(GlobalVariableCheck(GvKey("TroughLow"))) g_troughLow = MathMin(g_troughLow, GlobalVariableGet(GvKey("TroughLow")));
         if(GlobalVariableCheck(GvKey("StopPx")))    g_stopPx    = GlobalVariableGet(GvKey("StopPx"));
      }
   }

   g_initialized = true;
   SaveState();
   RenderStatusDashboard();
   PrintFormat("[AuLab AO v1.0] Ready %s %s | AO(%d,%d) EMA=%d ATR=%d | Dynamic=%s(%.2f%%) Magic=%I64u",
               _Symbol, EnumToString(InpTimeframe), InpAoFast, InpAoSlow, InpMacroEma, InpAtrPeriod,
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
      g_pendingExit = false; g_lastPosSign = 0; g_posIdent = 0; g_stopPx = 0.0;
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

   double closePx = iClose(_Symbol, InpTimeframe, 1);
   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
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
      g_peakHigh       = (posSign != 0) ? entryPx : 0.0;
      g_troughLow      = (posSign != 0) ? entryPx : 0.0;
      if(posSign == 0) g_stopPx = 0.0;
   }

   bool isPreFill = (g_entryBarTime > 0 && barTime < g_entryBarTime);
   g_lastBarTime = barTime;
   if(isPreFill) { SaveState(); RenderStatusDashboard(); return; }

   if(posSign > 0)
   {
      g_peakHigh = MathMax(g_peakHigh, highPx);
      g_stopPx   = MathMax(g_stopPx, g_peakHigh - InpTrailMult * g_atr);
      if(closePx <= g_stopPx || (g_prevAo >= 0.0 && g_ao < 0.0))
      {
         if(!CloseAllEaPositions("ao_long_exit")) g_pendingExit = true;
         else { g_lastPosSign = 0; g_posIdent = 0; g_stopPx = 0.0; }
      }
      else
      {
         SyncHardStop(1, g_stopPx);
      }
   }
   else if(posSign < 0)
   {
      g_troughLow = MathMin(g_troughLow, lowPx);
      g_stopPx    = (g_stopPx > 0.0) ? MathMin(g_stopPx, g_troughLow + InpTrailMult * g_atr)
                                     : (g_troughLow + InpTrailMult * g_atr);
      if(closePx >= g_stopPx || (g_prevAo <= 0.0 && g_ao > 0.0))
      {
         if(!CloseAllEaPositions("ao_short_exit")) g_pendingExit = true;
         else { g_lastPosSign = 0; g_posIdent = 0; g_stopPx = 0.0; }
      }
      else
      {
         SyncHardStop(-1, g_stopPx);
      }
   }
   else if(g_prevAo <= 0.0 && g_ao > 0.0 && closePx > g_ema)
   {
      double lots = CalcOrderLots(g_atr);
      OpenDirection(1, lots, highPx, closePx - InpInitStopMult * g_atr, "AOMom_Long");
   }
   else if(g_prevAo >= 0.0 && g_ao < 0.0 && closePx < g_ema)
   {
      double lots = CalcOrderLots(g_atr);
      OpenDirection(-1, lots, lowPx, closePx + InpInitStopMult * g_atr, "AOMom_Short");
   }

   RenderStatusDashboard();
   SaveState();
}
//+------------------------------------------------------------------+
