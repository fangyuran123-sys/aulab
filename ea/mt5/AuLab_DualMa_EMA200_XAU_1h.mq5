//+------------------------------------------------------------------+
//|                                   AuLab_DualMa_EMA200_XAU_1h.mq5 |
//|          1:1 port of AuLab builtin_dual_ma_ema200 (tuned 1h preset) |
//|  Preset: fast=10, slow=40, ema200=200, chandelier=3.5, be=1.5    |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "2.00"
#property description "EMA200宏观趋势 · 10/40/200(调优) - 清爽实盘版 (固定0.04手)"

#include <Trade/Trade.mqh>

//--- Input parameters (1:1 AuLab tuned Arena preset, Netting单EA模式)
input double          InpLots                  = 0.04;         // 固定下单手数
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input int             InpFastPeriod            = 10;           // 快线 EMA 周期
input int             InpSlowPeriod            = 40;           // 慢线 EMA 周期
input int             InpEmaFilterPeriod       = 200;          // 大周期过滤 EMA 周期
input int             InpReentryLookback       = 10;           // 二次上车突破回看根数
input int             InpCooldownBars          = 2;            // 出场后冷却 K线数
input int             InpAtrPeriod             = 14;           // Wilder ATR 周期
input double          InpChandelierMult        = 3.5;          // 吊灯回撤 ATR 倍数
input double          InpBreakevenAtr          = 1.5;          // 保本触发 ATR 倍数 (0=禁用)
input bool            InpBrokerHardStop        = false;        // false=按K线收盘触发吊灯(与回测一致); true=同步服务器硬止损
input ulong           InpMagicNumber           = 0;            // EA Magic号 (0=Netting单EA管理全仓; >0按Magic隔离)
input int             InpMaxSpreadPoints       = 80;           // 实盘最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)

//--- Global state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastCommentTs  = 0;
datetime                g_entryExactTime = 0;
datetime                g_entryBarTime   = 0;
ulong                   g_posIdent       = 0;
double                  g_trailAnchor    = 0.0;
int                     g_lastPosSign    = 0;
int                     g_cooldown       = 0;
bool                    g_selfClosedBar  = false;
bool                    g_pendingExit    = false;
int                     g_pendingRevDir  = 0;

// Incremental Backtrader Wilder ATR & SMA-seeded EMAs
bool                    g_indReady       = false;
datetime                g_indLastBar     = 0;
double                  g_atr            = 0.0;
double                  g_emaFast        = 0.0;
double                  g_emaSlow        = 0.0;
double                  g_emaMacro       = 0.0;
double                  g_prevNonzeroDiff= 0.0;
int                     g_lastCross      = 0;

//+------------------------------------------------------------------+
//| State persistence (isolated Live vs Strategy Tester)             |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_EMA200_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("PosIdent"),    (double)g_posIdent);
   GlobalVariableSet(GvKey("Anchor"),      g_trailAnchor);
   GlobalVariableSet(GvKey("LastPosSign"), (double)g_lastPosSign);
   GlobalVariableSet(GvKey("Cooldown"),    (double)g_cooldown);
   GlobalVariableSet(GvKey("PendingExit"), g_pendingExit ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("PendingRev"),  (double)g_pendingRevDir);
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
//| Backtrader Wilder ATR + SMA-seeded EMA + CrossOver               |
//+------------------------------------------------------------------+
bool UpdateIndicators(const datetime barOpenTime)
{
   if(g_indReady && barOpenTime <= g_indLastBar) return true;

   if(!g_indReady)
   {
      int avail = iBars(_Symbol, InpTimeframe);
      int reqMin = MathMax(MathMax(InpEmaFilterPeriod, InpFastPeriod), MathMax(InpSlowPeriod, InpAtrPeriod + 1));
      int count = MathMin(avail - 1, 5000);
      if(count < reqMin) return false;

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
      g_atr = trSum / (double)InpAtrPeriod;
      for(int i = InpAtrPeriod + 1; i < count; i++)
      {
         double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
         g_atr = ((InpAtrPeriod - 1.0) * g_atr + tr) / (double)InpAtrPeriod;
      }

      double aF = 2.0 / (InpFastPeriod + 1.0), aS = 2.0 / (InpSlowPeriod + 1.0), aM = 2.0 / (InpEmaFilterPeriod + 1.0);
      double fSum = 0, sSum = 0, mSum = 0;
      int startCross = MathMax(InpFastPeriod, InpSlowPeriod) - 1;
      g_prevNonzeroDiff = 0; g_lastCross = 0;

      for(int i = 0; i < count; i++)
      {
         double c = closes[i];
         if(i < InpFastPeriod) fSum += c;
         if(i == InpFastPeriod - 1) g_emaFast = fSum / InpFastPeriod;
         else if(i >= InpFastPeriod) g_emaFast += aF * (c - g_emaFast);

         if(i < InpSlowPeriod) sSum += c;
         if(i == InpSlowPeriod - 1) g_emaSlow = sSum / InpSlowPeriod;
         else if(i >= InpSlowPeriod) g_emaSlow += aS * (c - g_emaSlow);

         if(i < InpEmaFilterPeriod) mSum += c;
         if(i == InpEmaFilterPeriod - 1) g_emaMacro = mSum / InpEmaFilterPeriod;
         else if(i >= InpEmaFilterPeriod) g_emaMacro += aM * (c - g_emaMacro);

         if(i >= startCross)
         {
            double diff = g_emaFast - g_emaSlow;
            g_lastCross = (g_prevNonzeroDiff < 0 && diff > 0) ? 1 : ((g_prevNonzeroDiff > 0 && diff < 0) ? -1 : 0);
            if(diff != 0.0) g_prevNonzeroDiff = diff;
         }
      }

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
   g_atr = ((InpAtrPeriod - 1.0) * g_atr + tr) / (double)InpAtrPeriod;

   double c = closes[1];
   g_emaFast  += (2.0 / (InpFastPeriod + 1.0)) * (c - g_emaFast);
   g_emaSlow  += (2.0 / (InpSlowPeriod + 1.0)) * (c - g_emaSlow);
   g_emaMacro += (2.0 / (InpEmaFilterPeriod + 1.0)) * (c - g_emaMacro);

   double diff = g_emaFast - g_emaSlow;
   g_lastCross = (g_prevNonzeroDiff < 0 && diff > 0) ? 1 : ((g_prevNonzeroDiff > 0 && diff < 0) ? -1 : 0);
   if(diff != 0.0) g_prevNonzeroDiff = diff;
   g_indLastBar = barOpenTime;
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
         PrintFormat("[AuLab EMA200] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab EMA200] Closed #%I64u (%s)", ticket, reason);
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
      PrintFormat("[AuLab EMA200] OrderCheck blocked: %u (%s)", res.retcode, res.comment);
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
            PrintFormat("[AuLab EMA200] SL modify rejected #%I64u: %u", t, rc);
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

   double sl = 0, rawSl = (dir > 0) ? (SymbolInfoDouble(_Symbol, SYMBOL_ASK) - g_atr * InpChandelierMult)
                                    : (SymbolInfoDouble(_Symbol, SYMBOL_BID) + g_atr * InpChandelierMult);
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

//+------------------------------------------------------------------+
//| Lifecycle: OnInit / OnDeinit / OnTick                            |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpFastPeriod < 1 || InpSlowPeriod < 1 || InpEmaFilterPeriod < 1 || InpReentryLookback < 1 || InpAtrPeriod < 1 || InpChandelierMult <= 0 || InpCooldownBars < 0)
   { Alert("[AuLab EMA200] 参数无效：周期与吊灯倍数必须为正数。"); return INIT_PARAMETERS_INCORRECT; }
   if(!ValidateFixedLots(InpLots))
   { Alert(StringFormat("[AuLab EMA200] %s 不支持固定 %.2f 手", _Symbol, InpLots)); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   if(GlobalVariableCheck(GvKey("Cooldown")))    g_cooldown    = MathMax(0, (int)GlobalVariableGet(GvKey("Cooldown")));
   if(GlobalVariableCheck(GvKey("PendingExit"))) g_pendingExit = (GlobalVariableGet(GvKey("PendingExit")) > 0.5);
   if(GlobalVariableCheck(GvKey("PendingRev")))  g_pendingRevDir = (int)GlobalVariableGet(GvKey("PendingRev"));
   if(GlobalVariableCheck(GvKey("PosIdent")))    g_posIdent    = (ulong)GlobalVariableGet(GvKey("PosIdent"));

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

   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0) UpdateIndicators(g_lastBarTime);
   g_initialized = true;
   SaveState();
   RenderStatusComment(g_lastPosSign, ep);
   PrintFormat("[AuLab EMA200 v2.0] Ready %s %s | EMA(%d/%d/%d) | Lots=%.2f (Netting单EA)",
               _Symbol, EnumToString(InpTimeframe), InpFastPeriod, InpSlowPeriod, InpEmaFilterPeriod, InpLots);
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

   if(!g_indReady)
   {
      Comment(StringFormat("AuLab EMA200 %s (%s) | 运行中 (等待/预热K线)\n持仓: %s | 现价: %.2f | 点差: %d | 距收盘: %s",
                           _Symbol, EnumToString(InpTimeframe), posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), bid, spread, cd));
      return;
   }

   if(posSign != 0)
   {
      double stopPx = (posSign > 0) ? (g_trailAnchor - g_atr * InpChandelierMult) : (g_trailAnchor + g_atr * InpChandelierMult);
      if(InpBreakevenAtr > 0 && entryPx > 0 && ((posSign > 0 ? g_trailAnchor - entryPx : entryPx - g_trailAnchor) >= g_atr * InpBreakevenAtr))
         stopPx = (posSign > 0) ? MathMax(stopPx, entryPx) : MathMin(stopPx, entryPx);
      Comment(StringFormat("AuLab EMA200 %s (%s) | 运行中\n持仓: %s %.2f | 吊灯线: %.2f | 现价: %.2f\nEMA(%d/%d/%d): %.2f / %.2f / %.2f | 点差: %d/%d | 距收盘: %s",
                           _Symbol, EnumToString(InpTimeframe), posSign > 0 ? "多单" : "空单", InpLots, stopPx, bid,
                           InpFastPeriod, InpSlowPeriod, InpEmaFilterPeriod, g_emaFast, g_emaSlow, g_emaMacro, spread, InpMaxSpreadPoints, cd));
      return;
   }

   Comment(StringFormat("AuLab EMA200 %s (%s) | 运行中\n持仓: 空仓 | 现价: %.2f | 冷却: %d\nEMA(%d/%d/%d): %.2f / %.2f / %.2f | 点差: %d/%d | 距收盘: %s",
                        _Symbol, EnumToString(InpTimeframe), bid, g_cooldown,
                        InpFastPeriod, InpSlowPeriod, InpEmaFilterPeriod, g_emaFast, g_emaSlow, g_emaMacro, spread, InpMaxSpreadPoints, cd));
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
      if(g_pendingRevDir != 0 && g_indReady)
         OpenDirection(g_pendingRevDir, g_pendingRevDir > 0 ? "AuLab_EMA200_CrossLong" : "AuLab_EMA200_CrossShort");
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

   int minWarmup = MathMax(MathMax(InpEmaFilterPeriod, InpReentryLookback + 1), InpAtrPeriod + 1) + 1;
   if(iBars(_Symbol, InpTimeframe) < minWarmup) return;

   double closePx = iClose(_Symbol, InpTimeframe, 1);
   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
   if(closePx <= 0 || highPx <= 0 || lowPx <= 0 || !UpdateIndicators(barTime))
      return;

   double entryPx; datetime eo; ulong pid;
   int posSign = GetEaPosition(entryPx, eo, pid);
   if(posSign != g_lastPosSign || (pid != 0 && pid != g_posIdent))
   {
      if(g_lastPosSign != 0 && posSign == 0 && !g_selfClosedBar)
         g_cooldown = InpCooldownBars;
      g_lastPosSign    = posSign;
      g_posIdent       = pid;
      g_trailAnchor    = (posSign != 0) ? entryPx : 0.0;
      g_entryExactTime = eo;
      g_entryBarTime   = BarOpenOf(eo);
   }
   g_selfClosedBar = false;

   bool isPreFill = (g_entryBarTime > 0 && barTime < g_entryBarTime);

   // 1. Chandelier & breakeven management
   if(posSign != 0 && !isPreFill)
   {
      if(g_trailAnchor <= 0) g_trailAnchor = entryPx;
      if(g_entryBarTime == 0 || barTime > g_entryBarTime || (g_entryExactTime - g_entryBarTime <= 2))
         g_trailAnchor = (posSign > 0) ? MathMax(g_trailAnchor, highPx) : MathMin(g_trailAnchor, lowPx);

      double stopPx = (posSign > 0) ? (g_trailAnchor - g_atr * InpChandelierMult)
                                    : (g_trailAnchor + g_atr * InpChandelierMult);
      if(InpBreakevenAtr > 0 && ((posSign > 0 ? g_trailAnchor - entryPx : entryPx - g_trailAnchor) >= g_atr * InpBreakevenAtr))
         stopPx = (posSign > 0) ? MathMax(stopPx, entryPx) : MathMin(stopPx, entryPx);

      if((posSign > 0 && closePx <= stopPx) || (posSign < 0 && closePx >= stopPx))
      {
         g_selfClosedBar = true;
         g_cooldown = InpCooldownBars;
         if(!CloseAllEaPositions(StringFormat("chandelier_exit @ %.2f", stopPx))) g_pendingExit = true;
         else { g_lastPosSign = 0; g_trailAnchor = 0; g_posIdent = 0; }
         g_lastBarTime = barTime;
         SaveState();
         return;
      }

      SyncHardStop(posSign, stopPx);
      Comment(StringFormat("AuLab EMA200 %s | %s %.2f | 吊灯线 %.2f | EMA200 %.2f",
                           _Symbol, posSign > 0 ? "多单" : "空单", InpLots, stopPx, g_emaMacro));
   }

   // 2. Cooldown
   if(posSign == 0 && g_cooldown > 0)
   {
      g_cooldown--;
      g_lastBarTime = barTime;
      Comment(StringFormat("AuLab EMA200 %s | 冷却中 (%d bars) | EMA200 %.2f", _Symbol, g_cooldown, g_emaMacro));
      SaveState();
      return;
   }

   if(isPreFill) { g_lastBarTime = barTime; SaveState(); return; }

   // 3. Macro trend filter + Crossover / Re-entry
   bool allowLong = (closePx > g_emaMacro), allowShort = (closePx < g_emaMacro);

   if(g_lastCross > 0 && posSign <= 0 && allowLong)
   {
      g_lastBarTime = barTime;
      OpenDirection(1, "AuLab_EMA200_CrossLong");
      SaveState();
      return;
   }
   if(g_lastCross < 0 && posSign >= 0 && allowShort)
   {
      g_lastBarTime = barTime;
      OpenDirection(-1, "AuLab_EMA200_CrossShort");
      SaveState();
      return;
   }

   if(posSign == 0)
   {
      double highBuf[], lowBuf[];
      if(CopyHigh(_Symbol, InpTimeframe, 2, InpReentryLookback, highBuf) != InpReentryLookback ||
         CopyLow(_Symbol, InpTimeframe, 2, InpReentryLookback, lowBuf) != InpReentryLookback)
         return;

      g_lastBarTime = barTime;
      double rHigh = highBuf[ArrayMaximum(highBuf)], rLow = lowBuf[ArrayMinimum(lowBuf)];
      Comment(StringFormat("AuLab EMA200 %s | 空仓(%s) | EMA(%d/%d): %.2f/%.2f | EMA200 %.2f",
                           _Symbol, allowLong ? "只多" : "只空", InpFastPeriod, InpSlowPeriod, g_emaFast, g_emaSlow, g_emaMacro));

      if(g_emaFast > g_emaSlow && allowLong && closePx > rHigh) OpenDirection(1, "AuLab_EMA200_ReentryLong");
      else if(g_emaFast < g_emaSlow && allowShort && closePx < rLow) OpenDirection(-1, "AuLab_EMA200_ReentryShort");
   }
   else
   {
      g_lastBarTime = barTime;
   }
   SaveState();
}
//+------------------------------------------------------------------+
