//+------------------------------------------------------------------+
//|                               AuLab_RSRS_Keltner_Dual_XAU_1h.mq5 |
//|   1:1 port of AuLab builtin_rsrs_keltner_dual (Netting Dual EA)  |
//|  0.04 RSRS(18/200/0.55, NoStop) + 0.04 Keltner(20/15/2.75/5.5)   |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "RSRS + Keltner 双引擎净持仓组合 (1h · 0.04+0.04手 · 内部对冲减半成本)"

#include <Trade/Trade.mqh>

//--- Input parameters (1:1 AuLab 6.5yr Sharpe 1.070 Netting preset, 0.04 + 0.04 lots)
input double          InpRsrsLots              = 0.04;         // RSRS 子引擎下单手数
input double          InpKeltnerLots           = 0.04;         // Keltner 子引擎下单手数 (最大净仓 = 两者之和)
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)

//--- RSRS sub-engine parameters
input int             InpRsrsPeriod            = 18;           // RSRS 高低价回归窗口 N
input int             InpRsrsHistory           = 200;          // RSRS 标准化与波动率分位窗口 M
input double          InpRsrsThreshold         = 0.55;         // RSRS 多空对称阈值
input int             InpRsrsAtrPeriod         = 14;           // RSRS Wilder ATR 周期
input double          InpRsrsAtrStop           = 0.0;          // RSRS ATR 止损倍数 (0=无硬止损仅反转; 4.5=带防线)
input bool            InpUseVolumeWeight       = true;         // true=成交量加权WLS(无RealVolume自动用TickVolume); false=等权OLS

//--- Keltner sub-engine parameters
input int             InpKeltnerPeriod         = 20;           // Keltner 通道中线 SMA 周期
input int             InpKeltnerAtrPeriod      = 15;           // Keltner Wilder ATR 周期
input double          InpChannelMult           = 2.75;         // Keltner 通道半宽 ATR 倍数
input double          InpStopMult              = 5.5;          // Keltner 吊灯回撤 ATR 倍数
input int             InpReentryBars           = 10;           // Keltner 吊灯止损后同向突破冷却根数

//--- Execution safety
input bool            InpBrokerHardStop        = false;        // false=按K线收盘触发出场(与回测一致); true=同步吊灯服务端硬止损
input int             InpMaxSpreadPoints       = 80;           // 实盘最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input ulong           InpMagicNumber           = 202601;       // EA Magic号 (0=净持仓全仓; >0=锁仓按Magic隔离)
input bool            InpShowDashboard         = true;         // 显示图表暗色状态面板 (false=简洁文字)

//--- Global state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastCommentTs  = 0;
double                  g_lastMidPx      = 0.0;
double                  g_lastRsrsScore  = EMPTY_VALUE;
bool                    g_pendingClose   = false;
double                  g_pendingTarget  = 0.0;
int                     g_pendingR       = 0;
int                     g_pendingK       = 0;

// Virtual RSRS engine state
int                     g_rPos           = 0;
double                  g_rEntryPx       = 0.0;
int                     g_rBlocked       = 0;

// Virtual Keltner engine state
int                     g_kPos           = 0;
double                  g_kPeakClose     = 0.0;
datetime                g_kExitLong      = 0;
datetime                g_kExitShort     = 0;

// Incremental Wilder ATRs & rolling RSRS buffers
bool                    g_atrReady       = false;
double                  g_atrRsrs        = 0.0;
double                  g_atrKeltner     = 0.0;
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
   return StringFormat("AuLab_%s_%I64d_%s_DualRK_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("RPos"),       (double)g_rPos);
   GlobalVariableSet(GvKey("REntryPx"),   g_rEntryPx);
   GlobalVariableSet(GvKey("RBlocked"),   (double)g_rBlocked);
   GlobalVariableSet(GvKey("KPos"),       (double)g_kPos);
   GlobalVariableSet(GvKey("KPeakClose"), g_kPeakClose);
   GlobalVariableSet(GvKey("KExitLong"),  (double)g_kExitLong);
   GlobalVariableSet(GvKey("KExitShort"), (double)g_kExitShort);
   GlobalVariableSet(GvKey("PendingClr"), g_pendingClose ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("PendingTgt"), g_pendingTarget);
   GlobalVariableSet(GvKey("PendingR"),   (double)g_pendingR);
   GlobalVariableSet(GvKey("PendingK"),   (double)g_pendingK);
}

//+------------------------------------------------------------------+
//| Symbol / Lot / Account safety checks                             |
//+------------------------------------------------------------------+
double NormalizeLots(const double rawLots)
{
   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(step <= 0.0) return NormalizeDouble(rawLots, 2);
   return NormalizeDouble(MathRound(rawLots / step) * step, 2);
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
//| Dual Wilder SMMA ATR(period) & SMA(period)                       |
//+------------------------------------------------------------------+
bool UpdateWilderAtrOne(
   const double &highs[], const double &lows[], const double &closes[],
   const int count, const int period, const bool initMode, double &atrState)
{
   if(initMode)
   {
      if(count < period + 1) return false;
      double trSum = 0.0;
      for(int i = 1; i <= period; i++)
         trSum += MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
      atrState = trSum / (double)period;
      for(int i = period + 1; i < count; i++)
      {
         double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
         atrState = ((period - 1.0) * atrState + tr) / (double)period;
      }
      return true;
   }
   double tr = MathMax(highs[1] - lows[1], MathMax(MathAbs(highs[1] - closes[0]), MathAbs(lows[1] - closes[0])));
   atrState = ((period - 1.0) * atrState + tr) / (double)period;
   return true;
}

bool UpdateAtrs(const datetime barOpenTime)
{
   if(g_atrReady && barOpenTime <= g_atrLastBar) return true;

   if(!g_atrReady)
   {
      int avail = iBars(_Symbol, InpTimeframe);
      int count = MathMin(avail - 1, 5000);
      int reqMin = MathMax(InpRsrsAtrPeriod, InpKeltnerAtrPeriod) + 1;
      if(count < reqMin) return false;

      datetime times[]; double highs[], lows[], closes[];
      ArraySetAsSeries(times, false); ArraySetAsSeries(highs, false);
      ArraySetAsSeries(lows, false);  ArraySetAsSeries(closes, false);
      if(CopyTime(_Symbol, InpTimeframe, 1, count, times) != count ||
         CopyHigh(_Symbol, InpTimeframe, 1, count, highs) != count ||
         CopyLow(_Symbol, InpTimeframe, 1, count, lows) != count ||
         CopyClose(_Symbol, InpTimeframe, 1, count, closes) != count)
         return false;

      if(!UpdateWilderAtrOne(highs, lows, closes, count, InpRsrsAtrPeriod, true, g_atrRsrs) ||
         !UpdateWilderAtrOne(highs, lows, closes, count, InpKeltnerAtrPeriod, true, g_atrKeltner))
         return false;

      g_atrLastBar = times[count - 1];
      g_atrReady   = true;
      return true;
   }

   double highs[], lows[], closes[];
   ArraySetAsSeries(highs, false); ArraySetAsSeries(lows, false); ArraySetAsSeries(closes, false);
   if(CopyHigh(_Symbol, InpTimeframe, 1, 2, highs) != 2 ||
      CopyLow(_Symbol, InpTimeframe, 1, 2, lows) != 2 ||
      CopyClose(_Symbol, InpTimeframe, 1, 2, closes) != 2)
      return false;

   UpdateWilderAtrOne(highs, lows, closes, 2, InpRsrsAtrPeriod, false, g_atrRsrs);
   UpdateWilderAtrOne(highs, lows, closes, 2, InpKeltnerAtrPeriod, false, g_atrKeltner);
   g_atrLastBar = barOpenTime;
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
//| RSRS WLS regression + volatility (1:1 AuLab RsrsRegression)      |
//+------------------------------------------------------------------+
void ComputeWindowStats(
   const double &lows[], const double &highs[], const double &closes[], const long &vols[],
   const int endIdx, double &betaOut, double &r2Out, double &volOut)
{
   int n = InpRsrsPeriod;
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
      int totalNeeded = InpRsrsPeriod + InpRsrsHistory;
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

      ArrayResize(g_histBeta, InpRsrsHistory);
      ArrayResize(g_histVol,  InpRsrsHistory);
      double b = 0.0, r2 = 0.0, v = 0.0;
      for(int h = 0; h < InpRsrsHistory; h++)
      {
         int endIdx = InpRsrsPeriod + h;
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
      int winLen = InpRsrsPeriod + 1;
      double highs[], lows[], closes[]; long vols[];
      ArraySetAsSeries(highs, false); ArraySetAsSeries(lows, false); ArraySetAsSeries(closes, false);
      if(CopyHigh(_Symbol, InpTimeframe, 1, winLen, highs) != winLen ||
         CopyLow(_Symbol, InpTimeframe, 1, winLen, lows) != winLen ||
         CopyClose(_Symbol, InpTimeframe, 1, winLen, closes) != winLen ||
         !LoadVolumes(1, winLen, vols))
         return false;

      double b = 0.0, r2 = 0.0, v = 0.0;
      ComputeWindowStats(lows, highs, closes, vols, winLen - 1, b, r2, v);
      for(int h = 0; h < InpRsrsHistory - 1; h++)
      {
         g_histBeta[h] = g_histBeta[h + 1];
         g_histVol[h]  = g_histVol[h + 1];
      }
      g_histBeta[InpRsrsHistory - 1] = b;
      g_histVol[InpRsrsHistory - 1]  = v;
      g_lastR2                       = r2;
      g_rsrsLastBar                  = barOpenTime;
   }

   double curBeta = g_histBeta[InpRsrsHistory - 1];
   double curVol  = g_histVol[InpRsrsHistory - 1];
   if(curBeta == EMPTY_VALUE || curVol == EMPTY_VALUE || !MathIsValidNumber(curBeta) || !MathIsValidNumber(curVol))
      return true;

   double validB[], validV[];
   ArrayResize(validB, InpRsrsHistory);
   ArrayResize(validV, InpRsrsHistory);
   int vc = 0;
   double sumB = 0.0;
   for(int h = 0; h < InpRsrsHistory; h++)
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
   if(vc < MathMax(3, InpRsrsHistory / 2)) return true;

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
//| Net position inspection & target synchronization                 |
//+------------------------------------------------------------------+
bool IsOwnPosition()
{
   if(PositionGetString(POSITION_SYMBOL) != _Symbol) return false;
   if(InpMagicNumber > 0 && (ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) return false;
   return true;
}

double GetNetPosition()
{
   double netVol = 0.0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!IsOwnPosition()) continue;
      double vol = PositionGetDouble(POSITION_VOLUME);
      ENUM_POSITION_TYPE pt = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
      netVol += (pt == POSITION_TYPE_BUY) ? vol : -vol;
   }
   return NormalizeLots(netVol);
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

bool CloseAllSymbolPositions(const string reason)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!IsOwnPosition()) continue;
      if(!g_trade.PositionClose(ticket))
         PrintFormat("[AuLab Dual] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab Dual] Closed #%I64u (%s)", ticket, reason);
   }
   return (MathAbs(GetNetPosition()) < 1e-6);
}

bool TrimSymbolPositions(const double trimLots, const string reason)
{
   double rem = NormalizeLots(trimLots);
   double minLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   for(int i = PositionsTotal() - 1; i >= 0 && rem >= minLot - 1e-6; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!IsOwnPosition()) continue;
      double posVol = PositionGetDouble(POSITION_VOLUME);
      double stepVol = NormalizeLots(MathMin(posVol, rem));
      if(stepVol >= posVol - 1e-6)
      {
         if(g_trade.PositionClose(ticket))
         { PrintFormat("[AuLab Dual] Closed #%I64u (%s)", ticket, reason); rem = NormalizeLots(rem - posVol); }
      }
      else
      {
         if(g_trade.PositionClosePartial(ticket, stepVol))
         { PrintFormat("[AuLab Dual] Trimmed %.2f from #%I64u (%s)", stepVol, ticket, reason); rem = NormalizeLots(rem - stepVol); }
      }
   }
   return (rem < minLot - 1e-6);
}

bool OpenNetDelta(const int dir, const double lots, const string tag)
{
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
   { PrintFormat("[AuLab Dual] Spread %d > %d, skip open %.2f", SymbolInfoInteger(_Symbol, SYMBOL_SPREAD), InpMaxSpreadPoints, lots); return false; }

   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   MqlTradeRequest req; MqlTradeCheckResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL; req.symbol = _Symbol; req.volume = lots; req.type = otype;
   req.price = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   req.magic = InpMagicNumber; req.deviation = InpSlippagePoints; req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   { PrintFormat("[AuLab Dual] OrderCheck blocked %.2f: %u (%s)", lots, res.retcode, res.comment); return false; }

   bool sent = (dir > 0) ? g_trade.Buy(lots, _Symbol, 0, 0, 0, tag) : g_trade.Sell(lots, _Symbol, 0, 0, 0, tag);
   if(!sent) return false;
   uint rc = g_trade.ResultRetcode();
   return (rc == TRADE_RETCODE_DONE || rc == TRADE_RETCODE_DONE_PARTIAL || rc == TRADE_RETCODE_PLACED);
}

bool SyncNetPosition(const double rawTarget, const string tag)
{
   double target = NormalizeLots(rawTarget);
   double cur    = GetNetPosition();
   double minLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);

   if(MathAbs(target - cur) < minLot * 0.5)
   { g_pendingClose = false; g_pendingTarget = 0.0; return true; }

   // 1. Close to flat
   if(MathAbs(target) < minLot * 0.5)
   {
      if(!CloseAllSymbolPositions(tag))
      { g_pendingClose = true; g_pendingTarget = 0.0; return false; }
      g_pendingClose = false; g_pendingTarget = 0.0;
      return true;
   }

   // 2. Flip across zero: flatten first, then open new side
   if(cur * target < -1e-9)
   {
      if(!CloseAllSymbolPositions("net flip: " + tag))
      { g_pendingClose = true; g_pendingTarget = target; return false; }
      g_pendingClose = false; g_pendingTarget = 0.0;
      return OpenNetDelta(target > 0 ? 1 : -1, MathAbs(target), tag);
   }

   // 3. Same-side scale down
   if(MathAbs(target) < MathAbs(cur) - minLot * 0.5)
   {
      double trimAmt = NormalizeLots(MathAbs(cur) - MathAbs(target));
      if(!TrimSymbolPositions(trimAmt, tag))
      { g_pendingClose = true; g_pendingTarget = target; return false; }
      g_pendingClose = false; g_pendingTarget = 0.0;
      return true;
   }

   // 4. Open from flat or scale up
   double addAmt = NormalizeLots(MathAbs(target) - MathAbs(cur));
   return OpenNetDelta(target > 0 ? 1 : -1, addAmt, tag);
}

void SyncBrokerHardStop(const double netPos)
{
   if(!InpBrokerHardStop || MathAbs(netPos) < 1e-6) return;
   if(g_kPos == 0 || (double)g_kPos * netPos <= 0.0) return;

   int dir = (netPos > 0) ? 1 : -1;
   double rawSl = (dir > 0) ? (g_kPeakClose - g_atrKeltner * InpStopMult)
                            : (g_kPeakClose + g_atrKeltner * InpStopMult);
   if(rawSl <= 0.0) return;

   double tick = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double pt   = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   int digits  = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   double sl   = (tick > 0) ? NormalizeDouble(MathRound(rawSl / tick) * tick, digits) : NormalizeDouble(rawSl, digits);
   double minDist    = MathMax((double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * pt, pt);
   double freezeDist = (double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_FREEZE_LEVEL) * pt;
   double refPx      = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_BID) : SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   if((dir > 0 && sl >= refPx - minDist) || (dir < 0 && sl <= refPx + minDist)) return;
   if(freezeDist > 0 && MathAbs(refPx - sl) <= freezeDist) return;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong t = PositionGetTicket(i);
      if(t == 0 || !PositionSelectByTicket(t)) continue;
      if(!IsOwnPosition()) continue;
      double curSL = PositionGetDouble(POSITION_SL), curTP = PositionGetDouble(POSITION_TP);
      if(freezeDist > 0 && curSL > 0 && MathAbs(refPx - curSL) <= freezeDist) continue;
      if(MathAbs(curSL - sl) <= pt * 2.0) continue;
      g_trade.PositionModify(t, sl, curTP);
   }
}

//+------------------------------------------------------------------+
//| Sub-engine step logic (1:1 RsrsKeltnerDualStrategy)              |
//+------------------------------------------------------------------+
bool PassesKeltnerReentry(const int dir, const double closePx)
{
   if(InpReentryBars <= 0) return true;
   datetime exitTime = (dir > 0) ? g_kExitLong : g_kExitShort;
   if(exitTime <= 0) return true;

   int sh = iBarShift(_Symbol, InpTimeframe, exitTime, false);
   if(sh < 0) return true;
   if(sh - 1 > InpReentryBars) return true;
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

void StepRsrsEngine(const double closePx, const double score, int &targetOut)
{
   targetOut = g_rPos;

   if(g_rPos != 0 && InpRsrsAtrStop > 0.0)
   {
      double dist = g_atrRsrs * InpRsrsAtrStop;
      if((g_rPos > 0 && closePx <= g_rEntryPx - dist) || (g_rPos < 0 && closePx >= g_rEntryPx + dist))
      {
         g_rBlocked = g_rPos;
         targetOut  = 0;
         return;
      }
   }

   if(score == EMPTY_VALUE || !MathIsValidNumber(score)) return;
   if(MathAbs(score) <= InpRsrsThreshold) { g_rBlocked = 0; return; }

   if(score > InpRsrsThreshold && g_rPos <= 0 && g_rBlocked != 1)
   { g_rBlocked = 0; targetOut = 1; }
   else if(score < -InpRsrsThreshold && g_rPos >= 0 && g_rBlocked != -1)
   { g_rBlocked = 0; targetOut = -1; }
}

void StepKeltnerEngine(const datetime barTime, const double closePx, const double midPx, int &targetOut)
{
   targetOut = g_kPos;

   if(g_kPos != 0)
   {
      if(g_kPeakClose <= 0.0) g_kPeakClose = closePx;
      else g_kPeakClose = (g_kPos > 0) ? MathMax(g_kPeakClose, closePx) : MathMin(g_kPeakClose, closePx);

      double stopDist = g_atrKeltner * InpStopMult;
      double retreat  = (double)g_kPos * (g_kPeakClose - closePx);
      if(retreat > 0.0 && retreat >= stopDist)
      {
         if(g_kPos > 0) g_kExitLong  = barTime;
         else           g_kExitShort = barTime;
         targetOut = 0;
         return;
      }
   }

   double halfW = g_atrKeltner * InpChannelMult;
   double upper = midPx + halfW;
   double lower = midPx - halfW;
   int dir = (closePx > upper) ? 1 : ((closePx < lower) ? -1 : 0);
   if(dir == 0 || dir * g_kPos > 0) return;
   if(!PassesKeltnerReentry(dir, closePx)) return;
   targetOut = dir;
}

//+------------------------------------------------------------------+
//| Lifecycle: OnInit / OnDeinit / OnTick                            |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpRsrsPeriod < 3 || InpRsrsHistory < 3 || InpRsrsThreshold <= 0 || InpRsrsAtrPeriod < 2 || InpRsrsAtrStop < 0 ||
      InpKeltnerPeriod < 2 || InpKeltnerAtrPeriod < 2 || InpChannelMult <= 0 || InpStopMult <= 0 || InpReentryBars < 0)
   { Alert("[AuLab Dual] 参数无效：周期与通道/止损参数非法。"); return INIT_PARAMETERS_INCORRECT; }
   if(!ValidateFixedLots(InpRsrsLots) || !ValidateFixedLots(InpKeltnerLots) || !ValidateFixedLots(InpRsrsLots + InpKeltnerLots))
   { Alert(StringFormat("[AuLab Dual] %s 不支持 %.2f + %.2f 手配置", _Symbol, InpRsrsLots, InpKeltnerLots)); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   double actualNet = GetNetPosition();
   if(MathAbs(actualNet) < 1e-6)
   {
      g_rPos = 0; g_rEntryPx = 0.0; g_rBlocked = 0;
      g_kPos = 0; g_kPeakClose = 0.0;
      g_pendingClose = false; g_pendingTarget = 0.0; g_pendingR = 0; g_pendingK = 0;
   }
   else if(GlobalVariableCheck(GvKey("RPos")) && GlobalVariableCheck(GvKey("KPos")))
   {
      int sr = (int)GlobalVariableGet(GvKey("RPos"));
      int sk = (int)GlobalVariableGet(GvKey("KPos"));
      double expected = NormalizeLots(sr * InpRsrsLots + sk * InpKeltnerLots);
      if(MathAbs(expected - actualNet) < 1e-5)
      {
         g_rPos          = sr;
         g_kPos          = sk;
         g_rEntryPx      = GlobalVariableGet(GvKey("REntryPx"));
         g_rBlocked      = (int)GlobalVariableGet(GvKey("RBlocked"));
         g_kPeakClose    = GlobalVariableGet(GvKey("KPeakClose"));
         g_pendingClose  = (GlobalVariableGet(GvKey("PendingClr")) > 0.5);
         g_pendingTarget = GlobalVariableGet(GvKey("PendingTgt"));
         g_pendingR      = (int)GlobalVariableGet(GvKey("PendingR"));
         g_pendingK      = (int)GlobalVariableGet(GvKey("PendingK"));
      }
      else
      {
         PrintFormat("[AuLab Dual] Warning: 实际持仓 %.2f 与缓存状态 (R=%d,K=%d) 不一致，将重置双引擎虚拟仓位为空仓", actualNet, sr, sk);
         g_rPos = 0; g_kPos = 0; g_rEntryPx = 0.0; g_kPeakClose = 0.0;
      }
   }
   else
   {
      PrintFormat("[AuLab Dual] Warning: 检测到未归属已有持仓 %.2f 手，将从空仓虚拟状态开始并按净目标调整", actualNet);
      g_rPos = 0; g_kPos = 0;
   }

   if(GlobalVariableCheck(GvKey("KExitLong")))  g_kExitLong  = (datetime)GlobalVariableGet(GvKey("KExitLong"));
   if(GlobalVariableCheck(GvKey("KExitShort"))) g_kExitShort = (datetime)GlobalVariableGet(GvKey("KExitShort"));

   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0)
   {
      UpdateAtrs(g_lastBarTime);
      CalcSmaClose(InpKeltnerPeriod, g_lastMidPx);
      UpdateRsrs(g_lastBarTime, g_lastRsrsScore);
   }
   g_initialized = true;
   SaveState();
   RenderStatusComment(actualNet);
   PrintFormat("[AuLab Dual v1.0] Ready %s %s | RSRS(%.2f: N=%d,M=%d,Thr=%.2f,ATRStop=%.1f) + Keltner(%.2f: %d/%d,Ch=%.2f,Stop=%.1f)",
               _Symbol, EnumToString(InpTimeframe), InpRsrsLots, InpRsrsPeriod, InpRsrsHistory, InpRsrsThreshold, InpRsrsAtrStop,
               InpKeltnerLots, InpKeltnerPeriod, InpKeltnerAtrPeriod, InpChannelMult, InpStopMult);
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
   return StringFormat("AuLabDualRK_%I64u_", InpMagicNumber);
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

void RenderStatusComment(const double actualNet)
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;
   string pfx = HudPrefix();
   datetime curOpen = iTime(_Symbol, InpTimeframe, 0);
   string cd = FormatCountdown(curOpen);
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   bool isHedgeAcct = (AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING);
   string modeTag = (InpMagicNumber > 0) ? StringFormat("锁仓隔离 Magic:%I64u", InpMagicNumber) : (isHedgeAcct ? "⚠锁仓账Magic=0" : "净持仓模式");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx);
      Comment(StringFormat("AuLab RSRS+Keltner %s (%s) | %s | 净仓: %.2f | 现价: %.2f | 倒计时: %s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, actualNet, bid, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Bg", 14, 24, 465, 174);
   UpsertHudLabel(pfx + "Title", 26, 32,
                  StringFormat("AuLab RSRS+Keltner 双引擎  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  clrWhite, 9, true);

   if(!g_atrReady || !g_rsrsReady || g_lastMidPx <= 0.0)
   {
      int minWarmup = MathMax(InpRsrsPeriod + InpRsrsHistory, MathMax(InpKeltnerPeriod, MathMax(InpRsrsAtrPeriod, InpKeltnerAtrPeriod) + 1)) + 1;
      UpsertHudLabel(pfx + "R1", 26, 58, StringFormat("状态: 正在预热历史 K 线 (%d / %d)...", iBars(_Symbol, InpTimeframe), minWarmup), clrGold, 9, true);
      UpsertHudLabel(pfx + "R2", 26, 82, StringFormat("当前净仓: %.2f 手  |  现价: %.2f", actualNet, bid), clrSilver, 9);
      UpsertHudLabel(pfx + "R3", 26, 106, StringFormat("点差: %d/%d  |  K线倒计时: %s", spread, InpMaxSpreadPoints, cd), clrSilver, 9);
      ChartRedraw(0);
      return;
   }

   double halfW = g_atrKeltner * InpChannelMult;
   double kcLo = g_lastMidPx - halfW;
   double kcHi = g_lastMidPx + halfW;
   string scoreStr = (g_lastRsrsScore == EMPTY_VALUE || !MathIsValidNumber(g_lastRsrsScore)) ? "N/A" : StringFormat("%+.3f", g_lastRsrsScore);

   string dirText = (actualNet > 1e-6) ? StringFormat("引擎状态: 多头持仓 (RSRS=%d | Keltner=%d)", g_rPos, g_kPos)
                  : ((actualNet < -1e-6) ? StringFormat("引擎状态: 空头持仓 (RSRS=%d | Keltner=%d)", g_rPos, g_kPos)
                                         : StringFormat("引擎状态: 空仓待机 (RSRS=%d | Keltner=%d)", g_rPos, g_kPos));
   color dirClr = (actualNet > 1e-6) ? clrMediumSeaGreen : ((actualNet < -1e-6) ? clrTomato : clrLightSteelBlue);
   UpsertHudLabel(pfx + "R1", 26, 56, dirText, dirClr, 9, true);

   if(MathAbs(actualNet) > 1e-6)
   {
      double pnl = GetFloatingPnl();
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("净持仓: %s %.2f手  |  浮盈: %+.2f USD  |  现价: %.2f",
                                  actualNet > 0 ? "多" : "空", MathAbs(actualNet), pnl, bid),
                     pnl >= 0 ? clrMediumSeaGreen : clrTomato, 9, true);
   }
   else
   {
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("净持仓: 空仓 0.00手  |  现价: %.2f (等待 RSRS/Keltner 触发)", bid),
                     clrGainsboro, 9);
   }

   UpsertHudLabel(pfx + "R3", 26, 100,
                  StringFormat("RSRS 评分: %s (阈值 ±%.2f | R2=%.2f)  |  ATR(K): %.2f",
                               scoreStr, InpRsrsThreshold, g_lastR2, g_atrKeltner),
                  clrDeepSkyBlue, 9);

   string stopInfo = (g_kPos != 0 && g_kPeakClose > 0)
      ? StringFormat("  |  K吊灯: %.2f", (g_kPos > 0) ? (g_kPeakClose - g_atrKeltner * InpStopMult) : (g_kPeakClose + g_atrKeltner * InpStopMult))
      : "";
   UpsertHudLabel(pfx + "R4", 26, 122,
                  StringFormat("Keltner 通道: [%.2f ~ %.2f]%s", kcLo, kcHi, stopInfo),
                  clrOrange, 9);

   UpsertHudLabel(pfx + "R5", 26, 144,
                  StringFormat("点差: %d/%d  |  K线倒计时: %s  |  配置: %.2f+%.2f手",
                               spread, InpMaxSpreadPoints, cd, InpRsrsLots, InpKeltnerLots),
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

   if(g_pendingClose)
   {
      if(SyncNetPosition(g_pendingTarget, "retry pending sync"))
      {
         double px = iOpen(_Symbol, InpTimeframe, 0);
         if(px <= 0.0) px = SymbolInfoDouble(_Symbol, SYMBOL_BID);
         if(g_pendingR != g_rPos) { g_rPos = g_pendingR; g_rEntryPx = (g_rPos != 0) ? px : 0.0; }
         if(g_pendingK != g_kPos) { g_kPos = g_pendingK; g_kPeakClose = (g_kPos != 0) ? px : 0.0; }
      }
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
            if(!g_atrReady && g_lastBarTime > 0) UpdateAtrs(g_lastBarTime);
            if(g_lastMidPx <= 0.0) CalcSmaClose(InpKeltnerPeriod, g_lastMidPx);
            if(!g_rsrsReady && g_lastBarTime > 0) UpdateRsrs(g_lastBarTime, g_lastRsrsScore);
            RenderStatusComment(GetNetPosition());
         }
      }
      return;
   }

   int minWarmup = MathMax(InpRsrsPeriod + InpRsrsHistory, MathMax(InpKeltnerPeriod, MathMax(InpRsrsAtrPeriod, InpKeltnerAtrPeriod) + 1)) + 1;
   if(iBars(_Symbol, InpTimeframe) < minWarmup) { RenderStatusComment(GetNetPosition()); return; }

   double closePx = iClose(_Symbol, InpTimeframe, 1);
   double nextOpenPx = iOpen(_Symbol, InpTimeframe, 0);
   if(nextOpenPx <= 0.0) nextOpenPx = closePx;

   double midPx = 0.0, score = EMPTY_VALUE;
   if(closePx <= 0.0 || !UpdateAtrs(barTime) || !CalcSmaClose(InpKeltnerPeriod, midPx) || !UpdateRsrs(barTime, score))
      return;
   g_lastMidPx     = midPx;
   g_lastRsrsScore = score;

   int nextR = g_rPos, nextK = g_kPos;
   StepRsrsEngine(closePx, score, nextR);
   StepKeltnerEngine(barTime, closePx, midPx, nextK);

   double targetNet = NormalizeLots(nextR * InpRsrsLots + nextK * InpKeltnerLots);
   string tag = StringFormat("AuLab_Dual_R%d_K%d", nextR, nextK);

   if(nextR != g_rPos || nextK != g_kPos)
   {
      g_pendingR = nextR;
      g_pendingK = nextK;
      if(SyncNetPosition(targetNet, tag))
      {
         if(nextR != g_rPos)
         {
            g_rPos     = nextR;
            g_rEntryPx = (g_rPos != 0) ? nextOpenPx : 0.0;
         }
         if(nextK != g_kPos)
         {
            g_kPos       = nextK;
            g_kPeakClose = (g_kPos != 0) ? nextOpenPx : 0.0;
         }
      }
      else if(!g_pendingClose && MathAbs(GetNetPosition()) < 1e-6)
      {
         g_rPos = 0; g_rEntryPx = 0.0;
         g_kPos = 0; g_kPeakClose = 0.0;
      }
   }

   double actualNet = GetNetPosition();
   SyncBrokerHardStop(actualNet);
   g_lastBarTime   = barTime;
   g_lastCommentTs = TimeCurrent();
   RenderStatusComment(actualNet);
   SaveState();
}
//+------------------------------------------------------------------+
