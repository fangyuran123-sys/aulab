//+------------------------------------------------------------------+
//|                                            AuLab_RSRS_XAU_1h.mq5 |
//|           1:1 port of AuLab builtin_rsrs_timing (tuned 1h)       |
//|  Preset: period=18, history=200, threshold=0.55, atr_stop=4.5    |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "RSRS 阻力支撑相对强度多空择时 (1h调优主力) - 固定0.04手"

#include <Trade/Trade.mqh>

//--- Input parameters (1:1 AuLab IS/OOS tuned preset, Netting单EA模式)
input double          InpLots                  = 0.04;         // 固定下单手数
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input int             InpPeriod                = 18;           // 高低价回归窗口 N
input int             InpHistory               = 200;          // 标准化与波动率分位窗口 M
input double          InpThreshold             = 0.55;         // 多空对称阈值
input int             InpAtrPeriod             = 14;           // Wilder ATR 止损周期
input double          InpAtrStopMult           = 4.5;          // ATR 止损倍数 (0=禁用硬/收盘止损，仅靠反转)
input bool            InpUseVolumeWeight       = true;         // true=成交量加权WLS(现货若无RealVolume则自动用TickVolume); false=等权OLS
input bool            InpBrokerHardStop        = false;        // false=按K线收盘触发止损(与回测一致); true=同步服务器硬止损
input int             InpMaxSpreadPoints       = 80;           // 实盘最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)

//--- Global state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastCommentTs  = 0;
double                  g_lastScore      = EMPTY_VALUE;
datetime                g_entryBarTime   = 0;
ulong                   g_posIdent       = 0;
double                  g_entryPrice     = 0.0;
int                     g_lastPosSign    = 0;
int                     g_blockedSide    = 0;          // Anti-churn lock after ATR stop until score resets
bool                    g_pendingExit    = false;
int                     g_pendingRevDir  = 0;

// Incremental Wilder SMMA ATR & rolling RSRS buffers
bool                    g_atrReady       = false;
double                  g_wilderAtr      = 0.0;
datetime                g_atrLastBar     = 0;

bool                    g_rsrsReady      = false;
datetime                g_rsrsLastBar    = 0;
double                  g_histBeta[];
double                  g_histVol[];
double                  g_lastR2         = 0.0;

//+------------------------------------------------------------------+
//| State persistence (isolated Live vs Strategy Tester)             |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_RSRS_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, suffix);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("PosIdent"),    (double)g_posIdent);
   GlobalVariableSet(GvKey("LastPosSign"), (double)g_lastPosSign);
   GlobalVariableSet(GvKey("BlockedSide"), (double)g_blockedSide);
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
//| RSRS WLS regression + volatility (1:1 AuLab RsrsRegression)      |
//+------------------------------------------------------------------+
void ComputeWindowStats(
   const double &lows[], const double &highs[], const double &closes[], const long &vols[],
   const int endIdx, double &betaOut, double &r2Out, double &volOut)
{
   int n = InpPeriod;
   int start = endIdx - n + 1;

   double minLowAll = lows[start], maxLowAll = lows[start];
   double minLowPos = DBL_MAX, maxLowPos = -DBL_MAX;
   double sumW = 0.0;
   int posCount = 0;

   for(int i = start; i <= endIdx; i++)
   {
      double l = lows[i];
      if(l < minLowAll) minLowAll = l;
      if(l > maxLowAll) maxLowAll = l;
      double w = (InpUseVolumeWeight && vols[i] > 0) ? (double)vols[i] : 0.0;
      if(w > 0.0)
      {
         posCount++;
         sumW += w;
         if(l < minLowPos) minLowPos = l;
         if(l > maxLowPos) maxLowPos = l;
      }
   }

   bool useEqual = (!InpUseVolumeWeight || posCount < 2 || (maxLowPos - minLowPos) <= 0.0 || sumW <= 0.0);
   double meanX = 0.0, meanY = 0.0, denomW = useEqual ? (double)n : sumW;
   for(int i = start; i <= endIdx; i++)
   {
      double w = useEqual ? 1.0 : ((vols[i] > 0) ? (double)vols[i] : 0.0);
      meanX += w * lows[i];
      meanY += w * highs[i];
   }
   meanX /= denomW;
   meanY /= denomW;

   double xx = 0.0, yy = 0.0, xy = 0.0;
   for(int i = start; i <= endIdx; i++)
   {
      double w = useEqual ? 1.0 : ((vols[i] > 0) ? (double)vols[i] : 0.0);
      double x = lows[i] - meanX;
      double y = highs[i] - meanY;
      xx += w * x * x;
      yy += w * y * y;
      xy += w * x * y;
   }

   betaOut = (xx > 0.0 && (maxLowAll - minLowAll) > 0.0) ? (xy / xx) : EMPTY_VALUE;
   r2Out   = (xx > 0.0 && yy > 0.0) ? MathMin(1.0, (xy * xy) / (xx * yy)) : 0.0;

   // Close-to-close return std (ddof=0) over n+1 closes
   double rets[];
   ArrayResize(rets, n);
   double rSum = 0.0;
   for(int k = 0; k < n; k++)
   {
      double cPrev = closes[endIdx - n + k];
      double cCur  = closes[endIdx - n + k + 1];
      if(cPrev == 0.0) { volOut = EMPTY_VALUE; return; }
      double r = (cCur - cPrev) / cPrev;
      rets[k] = r;
      rSum += r;
   }
   double rMean = rSum / (double)n;
   double var = 0.0;
   for(int k = 0; k < n; k++)
   {
      double d = rets[k] - rMean;
      var += d * d;
   }
   volOut = MathSqrt(var / (double)n);
}

bool LoadVolumes(const int startShift, const int count, long &volsOut[])
{
   ArraySetAsSeries(volsOut, false);
   if(!InpUseVolumeWeight)
   {
      ArrayResize(volsOut, count);
      ArrayInitialize(volsOut, 1);
      return true;
   }
   long realV[], tickV[];
   ArraySetAsSeries(realV, false); ArraySetAsSeries(tickV, false);
   if(CopyRealVolume(_Symbol, InpTimeframe, startShift, count, realV) == count)
   {
      for(int i = 0; i < count; i++)
         if(realV[i] > 0) { ArrayCopy(volsOut, realV); return true; }
   }
   if(CopyTickVolume(_Symbol, InpTimeframe, startShift, count, tickV) == count)
   {
      ArrayCopy(volsOut, tickV);
      return true;
   }
   return false;
}

bool UpdateRsrs(const datetime barOpenTime, double &scoreOut)
{
   scoreOut = EMPTY_VALUE;

   if(!g_rsrsReady)
   {
      int totalNeeded = InpPeriod + InpHistory;
      if(iBars(_Symbol, InpTimeframe) - 1 < totalNeeded) return false;

      datetime times[]; double highs[], lows[], closes[]; long vols[];
      ArraySetAsSeries(times, false); ArraySetAsSeries(highs, false);
      ArraySetAsSeries(lows, false);  ArraySetAsSeries(closes, false);
      if(CopyTime(_Symbol, InpTimeframe, 1, totalNeeded, times) != totalNeeded ||
         CopyHigh(_Symbol, InpTimeframe, 1, totalNeeded, highs) != totalNeeded ||
         CopyLow(_Symbol, InpTimeframe, 1, totalNeeded, lows) != totalNeeded ||
         CopyClose(_Symbol, InpTimeframe, 1, totalNeeded, closes) != totalNeeded ||
         !LoadVolumes(1, totalNeeded, vols))
         return false;

      ArrayResize(g_histBeta, InpHistory);
      ArrayResize(g_histVol,  InpHistory);
      double b = 0.0, r2 = 0.0, v = 0.0;
      for(int h = 0; h < InpHistory; h++)
      {
         int endIdx = InpPeriod + h; // starts at index InpPeriod so endIdx - InpPeriod >= 0
         ComputeWindowStats(lows, highs, closes, vols, endIdx, b, r2, v);
         g_histBeta[h] = b;
         g_histVol[h]  = v;
         g_lastR2      = r2;
      }
      g_rsrsLastBar = times[totalNeeded - 1];
      g_rsrsReady   = true;
   }
   else if(barOpenTime > g_rsrsLastBar)
   {
      int winLen = InpPeriod + 1;
      double highs[], lows[], closes[]; long vols[];
      ArraySetAsSeries(highs, false); ArraySetAsSeries(lows, false); ArraySetAsSeries(closes, false);
      if(CopyHigh(_Symbol, InpTimeframe, 1, winLen, highs) != winLen ||
         CopyLow(_Symbol, InpTimeframe, 1, winLen, lows) != winLen ||
         CopyClose(_Symbol, InpTimeframe, 1, winLen, closes) != winLen ||
         !LoadVolumes(1, winLen, vols))
         return false;

      double b = 0.0, r2 = 0.0, v = 0.0;
      ComputeWindowStats(lows, highs, closes, vols, winLen - 1, b, r2, v);
      for(int h = 0; h < InpHistory - 1; h++)
      {
         g_histBeta[h] = g_histBeta[h + 1];
         g_histVol[h]  = g_histVol[h + 1];
      }
      g_histBeta[InpHistory - 1] = b;
      g_histVol[InpHistory - 1]  = v;
      g_lastR2                   = r2;
      g_rsrsLastBar              = barOpenTime;
   }

   double curBeta = g_histBeta[InpHistory - 1];
   double curVol  = g_histVol[InpHistory - 1];
   if(curBeta == EMPTY_VALUE || curVol == EMPTY_VALUE || !MathIsValidNumber(curBeta) || !MathIsValidNumber(curVol))
      return true;

   double validB[], validV[];
   ArrayResize(validB, InpHistory);
   ArrayResize(validV, InpHistory);
   int vc = 0;
   double sumB = 0.0;
   for(int h = 0; h < InpHistory; h++)
   {
      double bh = g_histBeta[h], vh = g_histVol[h];
      if(bh != EMPTY_VALUE && vh != EMPTY_VALUE && MathIsValidNumber(bh) && MathIsValidNumber(vh))
      {
         validB[vc] = bh;
         validV[vc] = vh;
         sumB += bh;
         vc++;
      }
   }
   if(vc < MathMax(3, InpHistory / 2)) return true;

   double meanB = sumB / (double)vc;
   double varB  = 0.0;
   int lessV = 0, eqV = 0;
   for(int i = 0; i < vc; i++)
   {
      double d = validB[i] - meanB;
      varB += d * d;
      if(validV[i] < curVol) lessV++;
      else if(validV[i] == curVol) eqV++;
   }
   double sigma = MathSqrt(varB / (double)vc);
   if(sigma <= 1e-12) return true;

   double z    = (curBeta - meanB) / sigma;
   double rank = ((double)lessV + ((double)eqV + 1.0) / 2.0) / (double)vc;
   scoreOut    = z * curBeta * MathPow(g_lastR2, 2.0 * rank);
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
         PrintFormat("[AuLab RSRS] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab RSRS] Closed #%I64u (%s)", ticket, reason);
   }
   double ep; datetime eo; ulong pid;
   return (GetEaPosition(ep, eo, pid) == 0);
}

bool ValidateAndCheckOrder(const ENUM_ORDER_TYPE otype, const int dir, const double rawSl, double &validSl, const string tag)
{
   validSl = 0.0;
   if(InpBrokerHardStop && InpAtrStopMult > 0)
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
      PrintFormat("[AuLab RSRS] OrderCheck blocked: %u (%s)", res.retcode, res.comment);
      return false;
   }
   return true;
}

void SyncHardStop(const int dir, const double rawSl)
{
   if(!InpBrokerHardStop || InpAtrStopMult <= 0 || rawSl <= 0) return;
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
            PrintFormat("[AuLab RSRS] SL modify rejected #%I64u: %u", t, rc);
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
      g_lastPosSign = 0; g_entryPrice = 0; g_posIdent = 0;
   }

   double sl = 0, rawSl = 0;
   if(InpAtrStopMult > 0 && g_atrReady)
      rawSl = (dir > 0) ? (SymbolInfoDouble(_Symbol, SYMBOL_ASK) - g_wilderAtr * InpAtrStopMult)
                        : (SymbolInfoDouble(_Symbol, SYMBOL_BID) + g_wilderAtr * InpAtrStopMult);

   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   if(!ValidateAndCheckOrder(otype, dir, rawSl, sl, tag)) { g_pendingRevDir = 0; return false; }

   bool sent = (dir > 0) ? g_trade.Buy(InpLots, _Symbol, 0, sl, 0, tag) : g_trade.Sell(InpLots, _Symbol, 0, sl, 0, tag);
   g_pendingRevDir = 0;
   if(sent && (g_trade.ResultRetcode() == TRADE_RETCODE_DONE || g_trade.ResultRetcode() == TRADE_RETCODE_DONE_PARTIAL || g_trade.ResultRetcode() == TRADE_RETCODE_PLACED))
   {
      g_lastPosSign  = GetEaPosition(ep, eo, g_posIdent);
      g_entryPrice   = (ep > 0) ? ep : g_trade.ResultPrice();
      g_entryBarTime = BarOpenOf((eo > 0) ? eo : TimeCurrent());
      g_blockedSide  = 0;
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
   if(InpPeriod < 3 || InpHistory < 3 || InpThreshold <= 0 || InpAtrPeriod < 2 || InpAtrStopMult < 0)
   { Alert("[AuLab RSRS] 参数无效：回归/历史窗口须>=3，阈值须为正数。"); return INIT_PARAMETERS_INCORRECT; }
   if(!ValidateFixedLots(InpLots))
   { Alert(StringFormat("[AuLab RSRS] %s 不支持固定 %.2f 手", _Symbol, InpLots)); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   if(GlobalVariableCheck(GvKey("BlockedSide"))) g_blockedSide  = (int)GlobalVariableGet(GvKey("BlockedSide"));
   if(GlobalVariableCheck(GvKey("PendingExit"))) g_pendingExit  = (GlobalVariableGet(GvKey("PendingExit")) > 0.5);
   if(GlobalVariableCheck(GvKey("PendingRev")))  g_pendingRevDir = (int)GlobalVariableGet(GvKey("PendingRev"));
   if(GlobalVariableCheck(GvKey("PosIdent")))    g_posIdent     = (ulong)GlobalVariableGet(GvKey("PosIdent"));

   double ep; datetime eo; ulong pid;
   g_lastPosSign = GetEaPosition(ep, eo, pid);
   if(g_lastPosSign != 0)
   {
      g_posIdent     = pid;
      g_entryPrice   = ep;
      g_entryBarTime = BarOpenOf(eo);
   }

   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0)
   {
      double atrTmp = 0.0;
      UpdateWilderAtr(g_lastBarTime, atrTmp);
      UpdateRsrs(g_lastBarTime, g_lastScore);
   }
   g_initialized = true;
   SaveState();
   RenderStatusComment(g_lastPosSign);
   PrintFormat("[AuLab RSRS v1.0] Ready %s %s | N=%d M=%d Thr=%.2f | ATR(%d)x%.1f | Lots=%.2f (Netting单EA)",
               _Symbol, EnumToString(InpTimeframe), InpPeriod, InpHistory, InpThreshold, InpAtrPeriod, InpAtrStopMult, InpLots);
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

   if(!g_atrReady || !g_rsrsReady || g_lastScore == EMPTY_VALUE || !MathIsValidNumber(g_lastScore))
   {
      Comment(StringFormat("AuLab RSRS %s (%s) | 运行中 (等待/预热K线: %d/%d)\n持仓: %s | 现价: %.2f | 点差: %d | 距收盘: %s",
                           _Symbol, EnumToString(InpTimeframe), iBars(_Symbol, InpTimeframe), InpPeriod + InpHistory + 1,
                           posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), bid, spread, cd));
      return;
   }

   Comment(StringFormat("AuLab RSRS %s (%s) | 运行中\n持仓: %s %.2f | 现价: %.2f\nRSRS评分: %+.3f (阈值 ±%.2f | R2=%.2f) | ATR: %.2f\n点差: %d/%d | 距下根收盘: %s",
                        _Symbol, EnumToString(InpTimeframe), posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), InpLots, bid,
                        g_lastScore, InpThreshold, g_lastR2, g_wilderAtr, spread, InpMaxSpreadPoints, cd));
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
      g_pendingExit = false; g_lastPosSign = 0; g_entryPrice = 0; g_posIdent = 0;
      if(g_pendingRevDir != 0 && g_rsrsReady)
         OpenDirection(g_pendingRevDir, g_pendingRevDir > 0 ? "AuLab_RSRS_Long" : "AuLab_RSRS_Short");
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
            if(!g_rsrsReady && g_lastBarTime > 0) UpdateRsrs(g_lastBarTime, g_lastScore);
            RenderStatusComment(curSign);
         }
      }
      return;
   }

   int minWarmup = MathMax(InpPeriod + InpHistory, InpAtrPeriod + 1) + 1;
   if(iBars(_Symbol, InpTimeframe) < minWarmup) return;

   double closePx = iClose(_Symbol, InpTimeframe, 1);
   double atrVal = 0.0, score = EMPTY_VALUE;
   if(closePx <= 0 || !UpdateWilderAtr(barTime, atrVal) || !UpdateRsrs(barTime, score))
      return;
   g_lastScore = score;

   double entryPx; datetime eo; ulong pid;
   int posSign = GetEaPosition(entryPx, eo, pid);
   if(posSign != g_lastPosSign || (pid != 0 && pid != g_posIdent))
   {
      if(g_lastPosSign != 0 && posSign == 0)
         g_blockedSide = g_lastPosSign; // Broker hard SL or manual close also prevents same-bar re-entry churn
      g_lastPosSign  = posSign;
      g_posIdent     = pid;
      g_entryPrice   = entryPx;
      g_entryBarTime = BarOpenOf(eo);
   }

   bool isPreFill = (g_entryBarTime > 0 && barTime < g_entryBarTime);

   // 1. ATR stop-loss (1:1 BaseGoldStrategy._apply_risk_rules atr_stop_mult)
   if(posSign != 0 && !isPreFill && InpAtrStopMult > 0)
   {
      double stopDist = atrVal * InpAtrStopMult;
      double stopPx   = (posSign > 0) ? (entryPx - stopDist) : (entryPx + stopDist);
      if((posSign > 0 && closePx <= stopPx) || (posSign < 0 && closePx >= stopPx))
      {
         g_blockedSide = posSign;
         if(!CloseAllEaPositions(StringFormat("atr_stop @ %.2f", stopPx))) g_pendingExit = true;
         else { g_lastPosSign = 0; g_entryPrice = 0; g_posIdent = 0; }
         g_lastBarTime = barTime;
         SaveState();
         return;
      }
      SyncHardStop(posSign, stopPx);
   }

   if(isPreFill) { g_lastBarTime = barTime; SaveState(); return; }

   g_lastBarTime = barTime;
   if(score == EMPTY_VALUE || !MathIsValidNumber(score))
   {
      Comment(StringFormat("AuLab RSRS %s | 指标无效/预热中", _Symbol));
      SaveState();
      return;
   }

   // Neutral band resets anti-churn lock
   if(MathAbs(score) <= InpThreshold)
   {
      g_blockedSide = 0;
      Comment(StringFormat("AuLab RSRS %s | %s | Score=%.3f (中性区间 ±%.2f) | R2=%.2f",
                           _Symbol, posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), score, InpThreshold, g_lastR2));
      SaveState();
      return;
   }

   Comment(StringFormat("AuLab RSRS %s | %s | Score=%.3f (阈值 ±%.2f) | ATR=%.2f",
                        _Symbol, posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), score, InpThreshold, atrVal));

   if(score > InpThreshold && posSign <= 0 && g_blockedSide != 1)
      OpenDirection(1, "AuLab_RSRS_Long");
   else if(score < -InpThreshold && posSign >= 0 && g_blockedSide != -1)
      OpenDirection(-1, "AuLab_RSRS_Short");

   SaveState();
}
//+------------------------------------------------------------------+
