//+------------------------------------------------------------------+
//|                                  AuLab_AdxRegimeDual_XAU_1h.mq5  |
//|     1:1 port of AuLab builtin_adx_regime_dual (Netting Dual EA)  |
//|  Default: #9 Pure Trend Leg (MrLots=0, TrendLots=0.04, 1h 12/12) |
//|  Alt:     #30 Dual-Leg (MrLots=0.04, TrendLots=0.04, z=2.4)      |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "ADX 双腿状态切换 (Z-score回归 + 唐奇安突破) - 支持单腿/双腿净持仓与Magic隔离"

#include <Trade/Trade.mqh>

//--- Input parameters (Default = #9 1h Pure Trend 12/12; set InpMrLots=0.04 for Dual-Leg)
input double          InpMrLots                = 0.00;         // 均值回归腿手数 (0=关闭; 15m/双腿可设 0.04)
input double          InpTrendLots             = 0.04;         // 趋势突破腿手数 (0=关闭)
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input int             InpAdxPeriod             = 14;           // ADX/DMI 周期
input double          InpAdxMrMax              = 20.0;         // 震荡回归 ADX 上限
input double          InpAdxTrendMin           = 25.0;         // 趋势突破 ADX 下限
input double          InpDiDiffMin             = 5.0;          // 趋势最小 |+DI - -DI| 差值
input int             InpEmaPeriod             = 50;           // 趋势顺势 EMA 周期
input int             InpDonchianPeriod        = 30;           // 唐奇安突破周期
input int             InpZPeriod               = 20;           // Z-score 回归窗口
input double          InpZEntry                = 2.4;          // Z-score 入场阈值
input double          InpZExit                 = 0.3;          // Z-score 回归平仓阈值
input int             InpAtrPeriod             = 14;           // Wilder ATR 周期
input double          InpMrStopAtr             = 2.0;          // 回归腿止损 ATR
input double          InpMrTrailAtr            = 1.5;          // 回归腿追踪 ATR
input double          InpTrendTrailAtr         = 5.5;          // 趋势腿吊灯 ATR
input int             InpMaxHoldBars           = 36;           // 时间止损 (K线根数, 0=禁用)
input ulong           InpMagicNumber           = 202605;       // EA Magic号 (0=Netting单EA管理全仓; >0按Magic隔离)
input int             InpMaxSpreadPoints       = 80;           // 实盘最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示图表暗色状态面板 (false=简洁文字)

//--- Global state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastCommentTs  = 0;
bool                    g_pendingClose   = false;
double                  g_pendingTarget  = 0.0;
int                     g_pendingMr      = 0;
int                     g_pendingTr      = 0;

// Virtual MR leg state
int                     g_mrPos          = 0;
double                  g_mrEntryPx      = 0.0;
double                  g_mrPeak         = 0.0;
double                  g_mrTrough       = 0.0;
int                     g_mrBarsHeld     = 0;

// Virtual Trend leg state
int                     g_trPos          = 0;
double                  g_trEntryPx      = 0.0;
double                  g_trPeak         = 0.0;
double                  g_trTrough       = 0.0;
int                     g_trBarsHeld     = 0;

// Incremental Wilder ATR, EMA, and Backtrader Wilder DMI/ADX
bool                    g_indReady       = false;
datetime                g_indLastBar     = 0;
double                  g_wilderAtr      = 0.0;
double                  g_emaVal         = 0.0;
double                  g_dmiAtr         = 0.0;
double                  g_smPlusDm       = 0.0;
double                  g_smMinusDm      = 0.0;
double                  g_adxVal         = 0.0;
double                  g_plusDi         = 0.0;
double                  g_minusDi        = 0.0;

//+//----------------------------------------------------------------+
//| State persistence                                                |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_AdxDual_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("MrPos"),      (double)g_mrPos);
   GlobalVariableSet(GvKey("MrEntry"),    g_mrEntryPx);
   GlobalVariableSet(GvKey("MrPeak"),     g_mrPeak);
   GlobalVariableSet(GvKey("MrTrough"),   g_mrTrough);
   GlobalVariableSet(GvKey("MrBars"),     (double)g_mrBarsHeld);
   GlobalVariableSet(GvKey("TrPos"),      (double)g_trPos);
   GlobalVariableSet(GvKey("TrEntry"),    g_trEntryPx);
   GlobalVariableSet(GvKey("TrPeak"),     g_trPeak);
   GlobalVariableSet(GvKey("TrTrough"),   g_trTrough);
   GlobalVariableSet(GvKey("TrBars"),     (double)g_trBarsHeld);
   GlobalVariableSet(GvKey("PendingClr"), g_pendingClose ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("PendingTgt"), g_pendingTarget);
   GlobalVariableSet(GvKey("PendingMr"),  (double)g_pendingMr);
   GlobalVariableSet(GvKey("PendingTr"),  (double)g_pendingTr);
}

//+//----------------------------------------------------------------+
//| Symbol / Lot / Filling checks                                    |
//+------------------------------------------------------------------+
bool ValidateLots(const double rawLots)
{
   if(rawLots == 0.0) return true;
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

//+//----------------------------------------------------------------+
//| Indicators: Backtrader Wilder ATR, EMA, DMI/ADX, Z-score         |
//+------------------------------------------------------------------+
void StepDmi(const double high, const double low, const double prevHigh, const double prevLow, const double prevClose)
{
   double tr = MathMax(high - low, MathMax(MathAbs(high - prevClose), MathAbs(low - prevClose)));
   double up = high - prevHigh;
   double dn = prevLow - low;
   double pDm = (up > dn && up > 0.0) ? up : 0.0;
   double mDm = (dn > up && dn > 0.0) ? dn : 0.0;

   double p = (double)InpAdxPeriod;
   g_dmiAtr    = ((p - 1.0) * g_dmiAtr + tr) / p;
   g_smPlusDm  = ((p - 1.0) * g_smPlusDm + pDm) / p;
   g_smMinusDm = ((p - 1.0) * g_smMinusDm + mDm) / p;

   if(g_dmiAtr > 1e-12)
   {
      g_plusDi  = 100.0 * g_smPlusDm / g_dmiAtr;
      g_minusDi = 100.0 * g_smMinusDm / g_dmiAtr;
   }
   else
   {
      g_plusDi  = 0.0;
      g_minusDi = 0.0;
   }
   double diSum = g_plusDi + g_minusDi;
   double dx = (diSum > 1e-12) ? (100.0 * MathAbs(g_plusDi - g_minusDi) / diSum) : 0.0;
   g_adxVal = ((p - 1.0) * g_adxVal + dx) / p;
}

bool UpdateIndicators(const datetime barOpenTime)
{
   if(g_indReady && barOpenTime <= g_indLastBar) return true;

   if(!g_indReady)
   {
      int avail = iBars(_Symbol, InpTimeframe);
      int count = MathMin(avail - 1, 5000);
      int need = MathMax(InpAdxPeriod * 2 + 2, MathMax(InpEmaPeriod, MathMax(InpAtrPeriod + 2, InpDonchianPeriod + 2)));
      if(count < need) return false;

      datetime times[]; double highs[], lows[], closes[];
      ArraySetAsSeries(times, false); ArraySetAsSeries(highs, false);
      ArraySetAsSeries(lows, false);  ArraySetAsSeries(closes, false);
      if(CopyTime(_Symbol, InpTimeframe, 1, count, times) != count ||
         CopyHigh(_Symbol, InpTimeframe, 1, count, highs) != count ||
         CopyLow(_Symbol, InpTimeframe, 1, count, lows) != count ||
         CopyClose(_Symbol, InpTimeframe, 1, count, closes) != count)
         return false;

      // 1. Wilder ATR(InpAtrPeriod)
      double trSum = 0.0;
      for(int i = 1; i <= InpAtrPeriod; i++)
         trSum += MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
      double atr = trSum / (double)InpAtrPeriod;
      for(int i = InpAtrPeriod + 1; i < count; i++)
      {
         double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
         atr = ((InpAtrPeriod - 1.0) * atr + tr) / (double)InpAtrPeriod;
      }

      // 2. EMA(InpEmaPeriod)
      double ema = 0.0;
      for(int i = 0; i < InpEmaPeriod; i++) ema += closes[i];
      ema /= (double)InpEmaPeriod;
      double alpha = 2.0 / ((double)InpEmaPeriod + 1.0);
      for(int i = InpEmaPeriod; i < count; i++) ema += alpha * (closes[i] - ema);

      // 3. Backtrader Wilder DMI/ADX(InpAdxPeriod)
      double dTrSum = 0.0, pDmSum = 0.0, mDmSum = 0.0;
      for(int i = 1; i <= InpAdxPeriod; i++)
      {
         dTrSum += MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
         double up = highs[i] - highs[i - 1];
         double dn = lows[i - 1] - lows[i];
         pDmSum += (up > dn && up > 0.0) ? up : 0.0;
         mDmSum += (dn > up && dn > 0.0) ? dn : 0.0;
      }
      g_dmiAtr    = dTrSum / (double)InpAdxPeriod;
      g_smPlusDm  = pDmSum / (double)InpAdxPeriod;
      g_smMinusDm = mDmSum / (double)InpAdxPeriod;

      double dxSum = 0.0;
      int adxSeedEnd = MathMin(count - 1, InpAdxPeriod * 2);
      for(int i = InpAdxPeriod + 1; i <= adxSeedEnd; i++)
      {
         double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
         double up = highs[i] - highs[i - 1];
         double dn = lows[i - 1] - lows[i];
         double pDm = (up > dn && up > 0.0) ? up : 0.0;
         double mDm = (dn > up && dn > 0.0) ? dn : 0.0;
         double p = (double)InpAdxPeriod;
         g_dmiAtr    = ((p - 1.0) * g_dmiAtr + tr) / p;
         g_smPlusDm  = ((p - 1.0) * g_smPlusDm + pDm) / p;
         g_smMinusDm = ((p - 1.0) * g_smMinusDm + mDm) / p;
         g_plusDi  = (g_dmiAtr > 1e-12) ? (100.0 * g_smPlusDm / g_dmiAtr) : 0.0;
         g_minusDi = (g_dmiAtr > 1e-12) ? (100.0 * g_smMinusDm / g_dmiAtr) : 0.0;
         double diSum = g_plusDi + g_minusDi;
         dxSum += (diSum > 1e-12) ? (100.0 * MathAbs(g_plusDi - g_minusDi) / diSum) : 0.0;
      }
      g_adxVal = dxSum / (double)InpAdxPeriod;
      for(int i = adxSeedEnd + 1; i < count; i++)
         StepDmi(highs[i], lows[i], highs[i - 1], lows[i - 1], closes[i - 1]);

      g_wilderAtr  = atr;
      g_emaVal     = ema;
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
   g_wilderAtr  = ((InpAtrPeriod - 1.0) * g_wilderAtr + tr) / (double)InpAtrPeriod;
   g_emaVal    += (2.0 / ((double)InpEmaPeriod + 1.0)) * (closes[1] - g_emaVal);
   StepDmi(highs[1], lows[1], highs[0], lows[0], closes[0]);
   g_indLastBar = barOpenTime;
   return true;
}

bool ComputeZScore(double &zOut)
{
   zOut = 0.0;
   double closes[];
   ArraySetAsSeries(closes, false);
   if(CopyClose(_Symbol, InpTimeframe, 1, InpZPeriod, closes) != InpZPeriod) return false;

   double mean = 0.0;
   for(int i = 0; i < InpZPeriod; i++) mean += closes[i];
   mean /= (double)InpZPeriod;

   double var = 0.0;
   for(int i = 0; i < InpZPeriod; i++)
   {
      double d = closes[i] - mean;
      var += d * d;
   }
   double std = MathSqrt(var / (double)InpZPeriod);
   if(std <= 1e-12) return false;
   zOut = (closes[InpZPeriod - 1] - mean) / std;
   return true;
}

//+//----------------------------------------------------------------+
//| Netting / Magic-isolated execution helpers                       |
//+------------------------------------------------------------------+
bool MatchesEaPosition(const ulong ticket)
{
   if(PositionGetString(POSITION_SYMBOL) != _Symbol) return false;
   if(InpMagicNumber > 0 && (ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) return false;
   return true;
}

double GetSignedLots()
{
   double netVol = 0.0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition(ticket)) continue;
      double vol = PositionGetDouble(POSITION_VOLUME);
      ENUM_POSITION_TYPE pt = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
      netVol += (pt == POSITION_TYPE_BUY) ? vol : -vol;
   }
   return netVol;
}

bool CloseAllEaPositions(const string reason)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition(ticket)) continue;
      if(!g_trade.PositionClose(ticket))
         PrintFormat("[AuLab AdxDual] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab AdxDual] Closed #%I64u (%s)", ticket, reason);
   }
   return (MathAbs(GetSignedLots()) <= 1e-6);
}

bool OpenDeltaOrder(const int dir, const double lots, const string tag)
{
   if(lots <= 1e-6) return true;
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
   { PrintFormat("[AuLab AdxDual] Spread %d > %d, skip %s", SymbolInfoInteger(_Symbol, SYMBOL_SPREAD), InpMaxSpreadPoints, tag); return false; }

   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   MqlTradeRequest req; MqlTradeCheckResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL; req.symbol = _Symbol; req.volume = lots; req.type = otype;
   req.price = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   req.magic = InpMagicNumber; req.deviation = InpSlippagePoints; req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   { PrintFormat("[AuLab AdxDual] OrderCheck blocked: %u (%s)", res.retcode, res.comment); return false; }

   bool sent = (dir > 0) ? g_trade.Buy(lots, _Symbol, 0, 0, 0, tag) : g_trade.Sell(lots, _Symbol, 0, 0, 0, tag);
   if(!sent)
   { PrintFormat("[AuLab AdxDual] Order failed: %u (%s)", g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription()); return false; }
   return true;
}

bool ApplyNetTarget(const double targetLots, const string tag)
{
   double cur = GetSignedLots();
   double diff = NormalizeDouble(targetLots - cur, 2);
   if(MathAbs(diff) <= 1e-6) return true;

   if(MathAbs(targetLots) <= 1e-6)
      return CloseAllEaPositions(tag);

   // Flipping across zero cleanly in two steps or partial reduction
   if(cur * targetLots < -1e-9)
   {
      if(!CloseAllEaPositions(tag + "_flip")) { g_pendingClose = true; g_pendingTarget = targetLots; return false; }
      return OpenDeltaOrder((targetLots > 0) ? 1 : -1, MathAbs(targetLots), tag);
   }

   if(MathAbs(targetLots) < MathAbs(cur) && InpMagicNumber > 0 && MQLInfoInteger(MQL_TRADE_ALLOWED))
   {
      // Reduce exposure via partial close on matching position
      double toReduce = MathAbs(diff);
      for(int i = PositionsTotal() - 1; i >= 0 && toReduce > 1e-6; i--)
      {
         ulong ticket = PositionGetTicket(i);
         if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
         if(!MatchesEaPosition(ticket)) continue;
         double vol = PositionGetDouble(POSITION_VOLUME);
         double part = MathMin(vol, toReduce);
         if(g_trade.PositionClosePartial(ticket, NormalizeDouble(part, 2)))
            toReduce = NormalizeDouble(toReduce - part, 2);
      }
      return (toReduce <= 1e-6);
   }

   return OpenDeltaOrder((diff > 0) ? 1 : -1, MathAbs(diff), tag);
}

//+//----------------------------------------------------------------+
//| Virtual sub-engines (1:1 AdxRegimeDualStrategy)                  |
//+------------------------------------------------------------------+
void StepMrLeg(const double openPx, const double highPx, const double lowPx, const double closePx,
               const double atrVal, const double adxVal, const bool zOk, const double zVal, int &mrTarget)
{
   if(mrTarget != g_mrPos)
   {
      g_mrPos = mrTarget;
      if(g_mrPos != 0)
      {
         g_mrEntryPx  = openPx;
         g_mrPeak     = MathMax(openPx, highPx);
         g_mrTrough   = MathMin(openPx, lowPx);
         g_mrBarsHeld = 1;
      }
      else
      {
         g_mrEntryPx = 0.0; g_mrPeak = 0.0; g_mrTrough = 0.0; g_mrBarsHeld = 0;
      }
   }
   else if(g_mrPos != 0)
   {
      g_mrBarsHeld++;
      g_mrPeak   = MathMax(g_mrPeak, highPx);
      g_mrTrough = MathMin(g_mrTrough, lowPx);
   }

   if(InpMrLots <= 1e-6) { mrTarget = 0; return; }

   if(g_mrPos != 0)
   {
      if(InpMaxHoldBars > 0 && g_mrBarsHeld >= InpMaxHoldBars) { mrTarget = 0; return; }
      double stopDist  = atrVal * InpMrStopAtr;
      double trailDist = atrVal * InpMrTrailAtr;
      if(g_mrPos > 0)
      {
         double hardStop  = g_mrEntryPx - stopDist;
         double trailStop = ((g_mrPeak - g_mrEntryPx) >= 0.8 * atrVal) ? (g_mrPeak - trailDist) : hardStop;
         if(closePx <= MathMax(hardStop, trailStop) || (zOk && zVal >= -InpZExit))
         { mrTarget = 0; return; }
      }
      else
      {
         double hardStop  = g_mrEntryPx + stopDist;
         double trailStop = ((g_mrEntryPx - g_mrTrough) >= 0.8 * atrVal) ? (g_mrTrough + trailDist) : hardStop;
         if(closePx >= MathMin(hardStop, trailStop) || (zOk && zVal <= InpZExit))
         { mrTarget = 0; return; }
      }
      return;
   }

   if(!zOk || adxVal > InpAdxMrMax) return;
   if(zVal <= -InpZEntry) mrTarget = 1;
   else if(zVal >= InpZEntry) mrTarget = -1;
}

void StepTrendLeg(const double openPx, const double highPx, const double lowPx, const double closePx,
                  const double atrVal, const double adxVal, const double dcHigh, const double dcLow, int &trTarget)
{
   if(trTarget != g_trPos)
   {
      g_trPos = trTarget;
      if(g_trPos != 0)
      {
         g_trEntryPx  = openPx;
         g_trPeak     = MathMax(openPx, highPx);
         g_trTrough   = MathMin(openPx, lowPx);
         g_trBarsHeld = 1;
      }
      else
      {
         g_trEntryPx = 0.0; g_trPeak = 0.0; g_trTrough = 0.0; g_trBarsHeld = 0;
      }
   }
   else if(g_trPos != 0)
   {
      g_trBarsHeld++;
      g_trPeak   = MathMax(g_trPeak, highPx);
      g_trTrough = MathMin(g_trTrough, lowPx);
   }

   if(InpTrendLots <= 1e-6) { trTarget = 0; return; }

   if(g_trPos != 0)
   {
      if(InpMaxHoldBars > 0 && g_trBarsHeld >= InpMaxHoldBars)
      {
         double unreal = (closePx - g_trEntryPx) * (double)g_trPos;
         if(unreal <= 0.0) { trTarget = 0; return; }
      }
      double trailDist = atrVal * InpTrendTrailAtr;
      if(g_trPos > 0 && closePx <= g_trPeak - trailDist) { trTarget = 0; return; }
      if(g_trPos < 0 && closePx >= g_trTrough + trailDist) { trTarget = 0; return; }
      return;
   }

   if(adxVal < InpAdxTrendMin) return;
   if(MathAbs(g_plusDi - g_minusDi) < InpDiDiffMin) return;

   if(g_plusDi > g_minusDi && closePx > g_emaVal && closePx > dcHigh) trTarget = 1;
   else if(g_minusDi > g_plusDi && closePx < g_emaVal && closePx < dcLow) trTarget = -1;
}

//+//----------------------------------------------------------------+
//| Lifecycle: OnInit / OnDeinit / OnTick                            |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpAdxPeriod < 5 || InpEmaPeriod < 5 || InpDonchianPeriod < 5 || InpZPeriod < 10 || InpAtrPeriod < 5 ||
      InpMrStopAtr <= 0 || InpMrTrailAtr <= 0 || InpTrendTrailAtr <= 0 || (InpMrLots <= 0 && InpTrendLots <= 0))
   { Alert("[AuLab AdxDual] 参数无效：周期/ATR倍数必须有效，且至少开启一条腿的手数 > 0。"); return INIT_PARAMETERS_INCORRECT; }
   if(!ValidateLots(InpMrLots) || !ValidateLots(InpTrendLots))
   { Alert("[AuLab AdxDual] 手数不符合品种最小/步长要求。"); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   if(GlobalVariableCheck(GvKey("MrPos")))      g_mrPos         = (int)GlobalVariableGet(GvKey("MrPos"));
   if(GlobalVariableCheck(GvKey("MrEntry")))    g_mrEntryPx     = GlobalVariableGet(GvKey("MrEntry"));
   if(GlobalVariableCheck(GvKey("MrPeak")))     g_mrPeak        = GlobalVariableGet(GvKey("MrPeak"));
   if(GlobalVariableCheck(GvKey("MrTrough")))   g_mrTrough      = GlobalVariableGet(GvKey("MrTrough"));
   if(GlobalVariableCheck(GvKey("MrBars")))     g_mrBarsHeld    = (int)GlobalVariableGet(GvKey("MrBars"));
   if(GlobalVariableCheck(GvKey("TrPos")))      g_trPos         = (int)GlobalVariableGet(GvKey("TrPos"));
   if(GlobalVariableCheck(GvKey("TrEntry")))    g_trEntryPx     = GlobalVariableGet(GvKey("TrEntry"));
   if(GlobalVariableCheck(GvKey("TrPeak")))     g_trPeak        = GlobalVariableGet(GvKey("TrPeak"));
   if(GlobalVariableCheck(GvKey("TrTrough")))   g_trTrough      = GlobalVariableGet(GvKey("TrTrough"));
   if(GlobalVariableCheck(GvKey("TrBars")))     g_trBarsHeld    = (int)GlobalVariableGet(GvKey("TrBars"));
   if(GlobalVariableCheck(GvKey("PendingClr"))) g_pendingClose  = (GlobalVariableGet(GvKey("PendingClr")) > 0.5);
   if(GlobalVariableCheck(GvKey("PendingTgt"))) g_pendingTarget = GlobalVariableGet(GvKey("PendingTgt"));
   if(GlobalVariableCheck(GvKey("PendingMr")))  g_pendingMr     = (int)GlobalVariableGet(GvKey("PendingMr"));
   if(GlobalVariableCheck(GvKey("PendingTr")))  g_pendingTr     = (int)GlobalVariableGet(GvKey("PendingTr"));

   if(!GlobalVariableCheck(GvKey("MrPos")) && !GlobalVariableCheck(GvKey("TrPos")))
   {
      double cur = GetSignedLots();
      if(MathAbs(cur) > 1e-6 && InpMrLots <= 1e-6 && InpTrendLots > 0)
      {
         g_trPos = (cur > 0) ? 1 : -1;
         g_pendingTr = g_trPos;
         g_trEntryPx = SymbolInfoDouble(_Symbol, SYMBOL_BID);
         g_trPeak = g_trEntryPx; g_trTrough = g_trEntryPx;
      }
   }

   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0) UpdateIndicators(g_lastBarTime);

   g_initialized = true;
   SaveState();
   RenderStatusComment();
   PrintFormat("[AuLab AdxDual v1.0] Ready %s %s | MR=%.2f TR=%.2f | ADX(%d)<=%.0f/>=%.0f DC=%d Trail=%.1f | Magic=%I64u",
               _Symbol, EnumToString(InpTimeframe), InpMrLots, InpTrendLots, InpAdxPeriod, InpAdxMrMax, InpAdxTrendMin,
               InpDonchianPeriod, InpTrendTrailAtr, InpMagicNumber);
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
   return StringFormat("AuLabADX_%I64u_", InpMagicNumber);
}

double GetFloatingPnl()
{
   double pnl = 0.0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition(ticket)) continue;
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

void RenderStatusComment()
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;
   string pfx = HudPrefix();
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double curLots = GetSignedLots();
   bool isHedgeAcct = (AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING);
   string modeTag = (InpMagicNumber > 0) ? StringFormat("锁仓隔离 Magic:%I64u", InpMagicNumber) : (isHedgeAcct ? "⚠锁仓账Magic=0" : "净持仓模式");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx);
      Comment(StringFormat("AuLab ADX双腿 %s (%s) | %s | 净仓: %.2f | 现价: %.2f | 倒计时: %s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, curLots, bid, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Bg", 14, 24, 465, 174);
   UpsertHudLabel(pfx + "Title", 26, 32,
                  StringFormat("AuLab ADX 双腿状态切换  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  clrWhite, 9, true);

   if(!g_indReady)
   {
      UpsertHudLabel(pfx + "R1", 26, 58, "状态: 正在预热历史 K 线与 ADX/DMI...", clrGold, 9, true);
      UpsertHudLabel(pfx + "R2", 26, 82, StringFormat("净持仓: %.2f 手  |  现价: %.2f", curLots, bid), clrSilver, 9);
      UpsertHudLabel(pfx + "R3", 26, 106, StringFormat("点差: %d/%d  |  K线倒计时: %s", spread, InpMaxSpreadPoints, cd), clrSilver, 9);
      ChartRedraw(0);
      return;
   }

   double zVal = 0.0;
   bool zOk = ComputeZScore(zVal);
   bool isTr = (g_adxVal >= InpAdxTrendMin);
   bool isMr = (g_adxVal <= InpAdxMrMax);
   string reg = isTr ? StringFormat("市场状态: 趋势区 (ADX=%.1f >= %.0f，启用突破腿)", g_adxVal, InpAdxTrendMin)
              : (isMr ? StringFormat("市场状态: 震荡区 (ADX=%.1f <= %.0f，回归模式)", g_adxVal, InpAdxMrMax)
                      : StringFormat("市场状态: 过渡观望 (ADX=%.1f，等待突破 %.0f)", g_adxVal, InpAdxTrendMin));
   color regClr = isTr ? clrMediumSeaGreen : (isMr ? clrGold : clrLightSteelBlue);
   UpsertHudLabel(pfx + "R1", 26, 56, reg, regClr, 9, true);

   if(MathAbs(curLots) > 1e-6)
   {
      double pnl = GetFloatingPnl();
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("持仓: %s %.2f手 (回归:%d / 趋势:%d)  |  浮盈: %+.2f USD",
                                  curLots > 0 ? "多" : "空", MathAbs(curLots), g_mrPos, g_trPos, pnl),
                     pnl >= 0 ? clrMediumSeaGreen : clrTomato, 9, true);
   }
   else
   {
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("持仓: 空仓待机  |  现价: %.2f (EMA%d=%.2f)", bid, InpEmaPeriod, g_emaVal),
                     clrGainsboro, 9);
   }

   UpsertHudLabel(pfx + "R3", 26, 100,
                  StringFormat("动量方向: +DI=%.1f / -DI=%.1f (差值 %.1f)  |  Z(%d)=%s",
                               g_plusDi, g_minusDi, MathAbs(g_plusDi - g_minusDi), InpZPeriod, zOk ? DoubleToString(zVal, 2) : "--"),
                  clrDeepSkyBlue, 9);
   UpsertHudLabel(pfx + "R4", 26, 122,
                  StringFormat("唐奇安(%d)  |  趋势吊灯: %.1f ATR  |  ATR(%d): %.2f",
                               InpDonchianPeriod, InpTrendTrailAtr, InpAtrPeriod, g_wilderAtr),
                  clrOrange, 9);
   UpsertHudLabel(pfx + "R5", 26, 144,
                  StringFormat("点差: %d/%d  |  K线倒计时: %s  |  配置: 回归%.2f/趋势%.2f",
                               spread, InpMaxSpreadPoints, cd, InpMrLots, InpTrendLots),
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
      if(!CloseAllEaPositions("retry pending flip")) return;
      g_pendingClose = false;
      if(MathAbs(g_pendingTarget) > 1e-6)
         OpenDeltaOrder((g_pendingTarget > 0) ? 1 : -1, MathAbs(g_pendingTarget), "AuLab_AdxDual_Flip");
      g_pendingTarget = 0.0;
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
            if(!g_indReady && g_lastBarTime > 0) UpdateIndicators(g_lastBarTime);
            RenderStatusComment();
         }
      }
      return;
   }

   int minWarmup = MathMax(InpAdxPeriod * 2 + 3, MathMax(InpEmaPeriod + 2, InpDonchianPeriod + 3));
   if(iBars(_Symbol, InpTimeframe) < minWarmup) return;

   double openPx  = iOpen(_Symbol, InpTimeframe, 1);
   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
   double closePx = iClose(_Symbol, InpTimeframe, 1);
   if(closePx <= 0 || !UpdateIndicators(barTime) || g_wilderAtr <= 1e-12) return;

   double hiBuf[], loBuf[];
   if(CopyHigh(_Symbol, InpTimeframe, 2, InpDonchianPeriod, hiBuf) != InpDonchianPeriod ||
      CopyLow(_Symbol, InpTimeframe, 2, InpDonchianPeriod, loBuf) != InpDonchianPeriod)
      return;

   double dcHigh = hiBuf[ArrayMaximum(hiBuf)];
   double dcLow  = loBuf[ArrayMinimum(loBuf)];
   double zVal = 0.0;
   bool zOk = ComputeZScore(zVal);

   int mrTarget = g_pendingMr;
   int trTarget = g_pendingTr;
   StepMrLeg(openPx, highPx, lowPx, closePx, g_wilderAtr, g_adxVal, zOk, zVal, mrTarget);
   StepTrendLeg(openPx, highPx, lowPx, closePx, g_wilderAtr, g_adxVal, dcHigh, dcLow, trTarget);

   g_pendingMr = mrTarget;
   g_pendingTr = trTarget;
   g_lastBarTime = barTime;

   double targetLots = NormalizeDouble((double)mrTarget * InpMrLots + (double)trTarget * InpTrendLots, 2);
   string tag = StringFormat("AuLab_AdxDual_M%d_T%d", mrTarget, trTarget);
   ApplyNetTarget(targetLots, tag);

   RenderStatusComment();
   SaveState();
}
//+------------------------------------------------------------------+
