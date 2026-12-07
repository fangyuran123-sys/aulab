//+------------------------------------------------------------------+
//|                                   AuLab_Mtf8hEhlersRviSar_XAU_1h.mq5
//|   1:1 port of AuLab builtin_mtf_8h_ehlers_rvi_sar
//|   +0h 交易日封柱 8H Ehlers RVI(6) + 8H 慢速抛物线 Slow-SAR(2.5 ATR)
//|   IAR 逆波动分位定仓 + 每日限1笔 + 8H 慢速抛物线 Slow-SAR(2.5 ATR) + 暗色HUD + Magic隔离
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "AuLab builtin_mtf_8h_ehlers_rvi_sar (W155 DUAL_PASS) +0h 8H Slow-SAR"

#include <Trade/Trade.mqh>

//--- 仓位与周期设置
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 宿主图表周期 (固定 H1)
input bool            InpUseAtrSizing          = true;         // true=按ATR动态风险定仓(复利); false=固定手数
input bool            InpUseIarSizing          = true;         // true=IAR逆ATR分位定仓[0.5x~1.5x]; false=恒定风险%
input double          InpRiskPctPerAtr         = 0.50;   // 基准每1倍ATR风险占净值(%)
input double          InpFixedLots             = 0.04;         // 固定下单手数 (仅关闭动态定仓时生效)
input double          InpMaxLots               = 1.00;         // 单笔动态下单最大手数上限

//--- 策略风控参数 (1:1 builtin_mtf_8h_ehlers_rvi_sar)
input int             InpAtrPeriod             = 14; // 风控 Wilder ATR 周期
input double          InpExitWidth             = 2.5; // 8H Slow-SAR 初始距离 (ATR, 默认 2.5)
input bool            InpOneEntryPerDay        = true;         // 每个 XAU 交易日最多入场 1 次

//--- 实盘执行、账户隔离与图表看板
input ulong           InpMagicNumber           = 202647;       // EA Magic号 (0=Netting全仓; >0=锁仓Magic隔离)
input bool            InpBrokerHardStop        = false;        // false=收盘触发离场(与回测一致); true=同步服务端SL
input int             InpMaxSpreadPoints       = 80;           // 最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示左上角暗色中文状态看板 (HUD)
input bool            InpShowChartLines        = true;         // 在图表绘制核心参考线与止损线

//--- Global state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastCommentTs  = 0;
datetime                g_entryExactTime = 0;
datetime                g_entryBarTime   = 0;
int                     g_lastEntryDay   = 0;
ulong                   g_posIdent       = 0;
int                     g_lastPosSign    = 0;
double                  g_entryPx        = 0.0;
double                  g_peakFav        = 0.0;
bool                    g_peakReady      = false;
double                  g_signalAtr      = 0.0;
double                  g_stopPrice      = 0.0;
double                  g_sarEp          = 0.0;
double                  g_sarAf          = 0.01;
bool                    g_pendingExit    = false;

//--- Latest evaluated indicator & signal snapshot
bool                    g_indReady       = false;
bool                    g_macroSealedNow = true;
double                  g_atr            = 0.0;
double                  g_effRiskPct     = 0.50;
double                  g_convictionMult = 1.0;
int                     g_lastSignalDir  = 0;
int                     g_stTrend        = 0;
int                     g_stFlip         = 0;
double                  g_macroClose     = 0.0;
double                  g_macroHigh      = 0.0;
double                  g_macroLow       = 0.0;
double                  g_macroPrevHigh  = 0.0;
double                  g_macroPrevLow   = 0.0;
double                  g_line1          = 0.0;
double                  g_line2          = 0.0;
string                  g_statusLine1    = "等待 K 线预热...";
string                  g_statusLine2    = "";

//+------------------------------------------------------------------+
//| State persistence                                                |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_W3Mtf8hRvi_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("PosIdent"),  (double)g_posIdent);
   GlobalVariableSet(GvKey("LastSign"),  (double)g_lastPosSign);
   GlobalVariableSet(GvKey("EntryPx"),   g_entryPx);
   GlobalVariableSet(GvKey("PeakFav"),   g_peakFav);
   GlobalVariableSet(GvKey("PeakReady"), g_peakReady ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("StopPx"),    g_stopPrice);
   GlobalVariableSet(GvKey("SarEp"),     g_sarEp);
   GlobalVariableSet(GvKey("SarAf"),     g_sarAf);
   GlobalVariableSet(GvKey("EntryDay"),  (double)g_lastEntryDay);
   GlobalVariableSet(GvKey("PendingEx"), g_pendingExit ? 1.0 : 0.0);
}

//+------------------------------------------------------------------+
//| XAU Trading Day key & bucket clock (NY 17:00 rollover)           |
//+------------------------------------------------------------------+
datetime ApproxUtcTime(const datetime barTimeServer)
{
   long gmtOffset = (long)TimeCurrent() - (long)TimeGMT();
   return (MathAbs(gmtOffset) <= 43200) ? (datetime)((long)barTimeServer - gmtOffset) : barTimeServer;
}

int XauTradingDayKey(const datetime barTimeServer)
{
   datetime shifted = ApproxUtcTime(barTimeServer) + 2 * 3600;
   MqlDateTime dt;
   TimeToStruct(shifted, dt);
   return dt.year * 10000 + dt.mon * 100 + dt.day;
}

long XauMacroBucketId(const datetime barTimeServer, const int macroHours)
{
   datetime shifted = ApproxUtcTime(barTimeServer) + 2 * 3600;
   MqlDateTime dt;
   TimeToStruct(shifted, dt);
   long dayKey = (long)dt.year * (long)10000 + (long)dt.mon * (long)100 + (long)dt.day;
   long bIdx   = (long)(dt.hour / macroHours);
   return dayKey * (long)100 + bIdx;
}

//+------------------------------------------------------------------+
//| Lot sizing (1:1 atr_unit_size + IAR midrank + conviction scale)  |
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

double CalcOrderLots(const double atrVal, const double riskPct, const double convMult)
{
   if(!InpUseAtrSizing) return NormalizeLotSize(InpFixedLots);
   if(atrVal <= 1e-9 || riskPct <= 0.0) return 0.0;

   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   if(equity <= 0.0) return 0.0;

   double tickSize = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double tickVal  = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double cSize    = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_CONTRACT_SIZE);
   double perPrice = (tickSize > 0.0 && tickVal > 0.0) ? (tickVal / tickSize) : MathMax(1.0, cSize);
   if(perPrice <= 1e-9) return 0.0;

   double riskMoney = equity * (riskPct / 100.0);
   double rawLots   = (riskMoney / (atrVal * perPrice)) * MathMax(0.1, MathMin(1.0, convMult));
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
//| Shared causal Wilder ATR, Median, SuperTrend & Macro Sealer      |
//+------------------------------------------------------------------+
bool BuildWilderAtrArray(const double &highs[], const double &lows[], const double &closes[],
                         const int n, const int period, double &atrOut[])
{
   if(n <= period + 1) return false;
   ArrayResize(atrOut, n);
   ArrayInitialize(atrOut, 0.0);
   double sum = 0.0;
   for(int i = 1; i <= period; i++)
      sum += MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
   double atr = sum / (double)period;
   atrOut[period] = atr;
   for(int i = period + 1; i < n; i++)
   {
      double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
      atr = ((double)(period - 1) * atr + tr) / (double)period;
      atrOut[i] = atr;
   }
   return true;
}

double CalcIarRiskPctFromAtr(const double &atrArr[], const int n, const int lookback)
{
   if(!InpUseIarSizing) return InpRiskPctPerAtr;
   if(n < lookback + 2) return 0.0;
   double cur = atrArr[n - 1];
   if(cur <= 1e-12) return 0.0;
   int valid = 0;
   double rankSum = 0.0;
   for(int i = n - 2; i >= 0 && valid < lookback; i--)
   {
      if(atrArr[i] > 1e-12)
      {
         if(atrArr[i] < cur) rankSum += 1.0;
         else if(MathAbs(atrArr[i] - cur) <= 1e-12) rankSum += 0.5;
         valid++;
      }
   }
   if(valid < lookback) return 0.0;
   return InpRiskPctPerAtr * (1.5 - rankSum / (double)lookback);
}

double CalcMedianSlice(const double &arr[], const int startIdx, const int count)
{
   if(count <= 0) return 0.0;
   double tmp[];
   ArrayResize(tmp, count);
   for(int i = 0; i < count; i++) tmp[i] = arr[startIdx + i];
   ArraySort(tmp);
   if((count % 2) == 1) return tmp[count / 2];
   return 0.5 * (tmp[count / 2 - 1] + tmp[count / 2]);
}

void ComputeSuperTrend(const double &highs[], const double &lows[], const double &closes[],
                       const double &atrArr[], const int n, const double mult,
                       int &dirOut, int &flipOut, double &stopLineOut)
{
   dirOut = 0; flipOut = 0; stopLineOut = 0.0;
   double up = 0.0, lo = 0.0;
   for(int i = 1; i < n; i++)
   {
      if(atrArr[i] <= 1e-12) continue;
      double hl2 = 0.5 * (highs[i] + lows[i]);
      double bu = hl2 + mult * atrArr[i];
      double bl = hl2 - mult * atrArr[i];
      if(dirOut == 0)
      {
         dirOut = -1; up = bu; lo = bl; flipOut = 0;
      }
      else
      {
         int prevDir = dirOut;
         double prevC = closes[i - 1];
         up = (prevC <= up) ? MathMin(bu, up) : bu;
         lo = (prevC >= lo) ? MathMax(bl, lo) : bl;
         if(dirOut < 0 && closes[i] > up) dirOut = 1;
         else if(dirOut > 0 && closes[i] < lo) dirOut = -1;
         flipOut = (dirOut != prevDir) ? dirOut : 0;
      }
      stopLineOut = (dirOut > 0) ? lo : up;
   }
}

int BuildSealedMacroBars(const MqlRates &rates[], const int nH1, const int macroHours,
                         double &mOpen[], double &mHigh[], double &mLow[], double &mClose[],
                         bool &sealedNowOut)
{
   sealedNowOut = false;
   if(nH1 < 4) return 0;
   ArrayResize(mOpen, 0); ArrayResize(mHigh, 0); ArrayResize(mLow, 0); ArrayResize(mClose, 0);

   long activeId = -1;
   double curO = 0, curH = 0, curL = 0, curC = 0;
   int cnt = 0;
   for(int i = 0; i < nH1; i++)
   {
      long bid = XauMacroBucketId(rates[i].time, macroHours);
      if(bid != activeId)
      {
         if(activeId >= 0)
         {
            ArrayResize(mOpen, cnt + 1); ArrayResize(mHigh, cnt + 1);
            ArrayResize(mLow, cnt + 1);  ArrayResize(mClose, cnt + 1);
            mOpen[cnt] = curO; mHigh[cnt] = curH; mLow[cnt] = curL; mClose[cnt] = curC;
            cnt++;
         }
         activeId = bid;
         curO = rates[i].open; curH = rates[i].high; curL = rates[i].low; curC = rates[i].close;
      }
      else
      {
         if(rates[i].high > curH) curH = rates[i].high;
         if(rates[i].low < curL)  curL = rates[i].low;
         curC = rates[i].close;
      }
   }
   // Check if the just-closed bar (rates[nH1-1]) is the scheduled terminal bar of its bucket
   datetime curBarOpen0 = iTime(_Symbol, InpTimeframe, 0);
   long curOpenId = (curBarOpen0 > 0) ? XauMacroBucketId(curBarOpen0, macroHours) : -1;
   if(activeId >= 0 && curOpenId != activeId)
   {
      ArrayResize(mOpen, cnt + 1); ArrayResize(mHigh, cnt + 1);
      ArrayResize(mLow, cnt + 1);  ArrayResize(mClose, cnt + 1);
      mOpen[cnt] = curO; mHigh[cnt] = curH; mLow[cnt] = curL; mClose[cnt] = curC;
      cnt++;
      sealedNowOut = true;
   }
   return cnt;
}

//+------------------------------------------------------------------+
//| Strategy-specific causal evaluation (1:1 builtin_mtf_8h_ehlers_rvi_sar)
//+------------------------------------------------------------------+
bool EvaluateStrategyOnClosedBars()
{
   MqlRates rates[];
   int copied = CopyRates(_Symbol, InpTimeframe, 1, 680, rates);
   if(copied < 200) { g_indReady = false; return false; }

   double mO[], mH[], mL[], mC[];
   bool sealedNow = false;
   int mN = BuildSealedMacroBars(rates, copied, 8, mO, mH, mL, mC, sealedNow);
   g_macroSealedNow = sealedNow;
   if(mN < 46) { g_indReady = false; return false; }

   double atr[];
   if(!BuildWilderAtrArray(mH, mL, mC, mN, InpAtrPeriod, atr)) { g_indReady = false; return false; }
   g_atr = atr[mN - 1];
   g_effRiskPct = CalcIarRiskPctFromAtr(atr, mN, 30);
   g_convictionMult = 1.0;
   g_macroClose = mC[mN - 1];
   g_macroHigh  = mH[mN - 1];
   g_macroLow   = mL[mN - 1];
   g_macroPrevHigh = mH[mN - 2];
   g_macroPrevLow  = mL[mN - 2];
   g_stTrend = 0; g_stFlip = 0; g_line1 = g_stopPrice;

   double w6[9] = {1, 3, 5, 6, 6, 6, 5, 3, 1};
   double rvi[4];
   for(int lag = 0; lag < 4; lag++)
   {
      int endIdx = mN - lag;
      double num = 0.0, den = 0.0;
      for(int k = 0; k < 9; k++)
      {
         int ix = endIdx - 9 + k;
         num += w6[k] * (mC[ix] - mO[ix]);
         den += w6[k] * (mH[ix] - mL[ix]);
      }
      rvi[lag] = (den > 1e-12) ? (num / den) : 0.0;
   }
   double sig = (rvi[3] + 2.0 * rvi[2] + 2.0 * rvi[1] + rvi[0]) / 6.0;
   double sma20 = 0.0;
   for(int i = mN - 20; i < mN; i++) sma20 += mC[i];
   sma20 /= 20.0;
   g_line2 = sma20;

   int side = 0;
   if(mC[mN - 1] > mH[mN - 2]) side = 1;
   else if(mC[mN - 1] < mL[mN - 2]) side = -1;
   if(side != 0 && ((double)side * (mC[mN - 1] - sma20) <= 0.0 || (double)side * rvi[0] <= 0.0 || (double)side * (rvi[0] - sig) <= 0.0))
      side = 0;

   g_lastSignalDir = side;
   g_statusLine1 = StringFormat("8H封柱:%s | 信号:%s | RVI6: %+.3f",
                                sealedNow ? "是(+0h)" : "盘中", side > 0 ? "多" : (side < 0 ? "空" : "观望"), rvi[0]);
   g_statusLine2 = StringFormat("8H SMA20: %.2f | RVI-Sig: %+.3f | SlowSAR: %.2f", sma20, rvi[0] - sig, g_stopPrice);

   g_indReady = (g_atr > 1e-12);
   return g_indReady;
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
         PrintFormat("[AuLab W3Mtf8hRvi] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab W3Mtf8hRvi] Closed #%I64u (%s)", ticket, reason);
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
   { PrintFormat("[AuLab W3Mtf8hRvi] Spread %d > %d, skip %s", SymbolInfoInteger(_Symbol, SYMBOL_SPREAD), InpMaxSpreadPoints, tag); return false; }

   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   MqlTradeRequest req; MqlTradeCheckResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL; req.symbol = _Symbol; req.volume = lots; req.type = otype;
   req.price = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   req.magic = InpMagicNumber; req.deviation = InpSlippagePoints; req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   { PrintFormat("[AuLab W3Mtf8hRvi] OrderCheck blocked: %u (%s)", res.retcode, res.comment); return false; }

   bool sent = (dir > 0) ? g_trade.Buy(lots, _Symbol, 0, 0, 0, tag) : g_trade.Sell(lots, _Symbol, 0, 0, 0, tag);
   if(!sent)
   { PrintFormat("[AuLab W3Mtf8hRvi] Order failed: %u (%s)", g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription()); return false; }

   double ep; datetime eo; ulong pid;
   g_lastPosSign    = GetEaPosition(ep, eo, pid);
   g_posIdent       = pid;
   g_entryPx        = (ep > 0) ? ep : req.price;
   g_entryExactTime = (eo > 0) ? eo : TimeCurrent();
   g_entryBarTime   = BarOpenOf(g_entryExactTime);
   g_peakFav        = g_entryPx;
   g_peakReady      = false;
   g_signalAtr      = g_atr;
   g_stopPrice      = g_entryPx - (double)dir * InpExitWidth * g_atr;
   g_sarEp          = g_entryPx;
   g_sarAf          = 0.01;

   SyncHardStop(dir, g_stopPrice);
   return true;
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
   return StringFormat("AuLabW3Mtf8hRvi_%I64u_", InpMagicNumber);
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

double CurrentDisplayStop(const int posSign)
{
   if(posSign == 0) return 0.0;
   return g_stopPrice;
}

void RenderStatusDashboard()
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;

   double entryPx, curVol, floatPnl, brokerSl;
   datetime eo; ulong pid;
   int posSign = GetEaPositionEx(entryPx, eo, pid, curVol, floatPnl, brokerSl);
   double stopPx = CurrentDisplayStop(posSign);

   string pfx = HudPrefix();
   UpsertHLine(pfx + "StopSL", InpShowChartLines && posSign != 0, stopPx,
               posSign > 0 ? clrDodgerBlue : clrTomato, STYLE_DASH, 2,
               StringFormat("8H EhlersRVI(1h托管) 8H SlowSAR %.2f", stopPx));
   UpsertHLine(pfx + "RefLine1", InpShowChartLines && g_indReady && g_line1 > 0.0, g_line1,
               clrDeepSkyBlue, STYLE_SOLID, 1, StringFormat("8H Slow-SAR %.2f", g_line1));
   UpsertHLine(pfx + "RefLine2", InpShowChartLines && g_indReady && g_line2 > 0.0, g_line2,
               clrMediumOrchid, STYLE_DOT, 1, StringFormat("8H SMA(20) %.2f", g_line2));

   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   bool isHedgeAcct = (AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING);
   string modeTag = (InpMagicNumber > 0) ? StringFormat("锁仓隔离 Magic:%I64u", InpMagicNumber) : (isHedgeAcct ? "⚠锁仓账Magic=0" : "净持仓模式");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx + "Hud_");
      Comment(StringFormat("AuLab 8H EhlersRVI(1h托管) %s (%s) | %s | %s | 现价:%.2f | 倒计时:%s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, g_statusLine1, bid, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Hud_Bg", 14, 24, 560, 178);
   color titleClr = (InpMagicNumber == 0 && isHedgeAcct) ? clrOrangeRed : clrWhite;
   UpsertHudLabel(pfx + "Hud_Title", 26, 32,
                  StringFormat("AuLab 8H EhlersRVI(1h托管) · W155 DUAL_PASS  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  titleClr, 9, true);

   color sigClr = (g_lastSignalDir > 0) ? clrLimeGreen : ((g_lastSignalDir < 0) ? clrTomato : clrGold);
   UpsertHudLabel(pfx + "Hud_R1", 26, 58, g_statusLine1, sigClr, 9, true);

   if(posSign != 0)
   {
      color pnlClr = (floatPnl >= 0.0) ? clrLimeGreen : clrTomato;
      UpsertHudLabel(pfx + "Hud_R2", 26, 82,
                     StringFormat("持仓: %s %.2f手 @ %.2f  |  浮盈: %+.2f  |  8H SlowSAR: %.2f",
                                  posSign > 0 ? "多单" : "空单", curVol, entryPx, floatPnl, stopPx),
                     pnlClr, 9);
   }
   else
   {
      double nextLots = CalcOrderLots(g_atr, g_effRiskPct > 0.0 ? g_effRiskPct : InpRiskPctPerAtr, g_convictionMult);
      UpsertHudLabel(pfx + "Hud_R2", 26, 82,
                     StringFormat("持仓: 空仓待机  |  现价: %.2f  |  下次预估下单: %.2f手", bid, nextLots),
                     clrSilver, 9);
   }

   UpsertHudLabel(pfx + "Hud_R3", 26, 106, g_statusLine2, clrDeepSkyBlue, 9);
   string szTag = InpUseAtrSizing
                  ? StringFormat("IAR定仓(当期%.3f%%/ATR, 信念%.2fx)", g_effRiskPct, g_convictionMult)
                  : StringFormat("固定手数(%.2f手)", InpFixedLots);
   UpsertHudLabel(pfx + "Hud_R4", 26, 130,
                  StringFormat("仓位: %s  |  ATR(%d): %.2f  |  离场: 8H SlowSAR", szTag, InpAtrPeriod, g_atr),
                  clrSilver, 9);
   UpsertHudLabel(pfx + "Hud_R5", 26, 154,
                  StringFormat("点差: %d/%d  |  K线倒计时: %s  |  Magic: %I64u",
                               spread, InpMaxSpreadPoints, cd, InpMagicNumber),
                  clrDarkGray, 9);
   ChartRedraw(0);
}

//+------------------------------------------------------------------+
//| Lifecycle                                                        |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpAtrPeriod < 2 || InpExitWidth <= 0.0)
   { Alert("[AuLab W3Mtf8hRvi] 参数无效，请检查 ATR 与离场参数。"); return INIT_PARAMETERS_INCORRECT; }
   if(!InpUseAtrSizing && !ValidateFixedLots(InpFixedLots))
   { Alert(StringFormat("[AuLab W3Mtf8hRvi] %s 不支持固定 %.2f 手", _Symbol, InpFixedLots)); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   if(GlobalVariableCheck(GvKey("PosIdent")))  g_posIdent     = (ulong)GlobalVariableGet(GvKey("PosIdent"));
   if(GlobalVariableCheck(GvKey("PendingEx"))) g_pendingExit  = (GlobalVariableGet(GvKey("PendingEx")) > 0.5);
   if(GlobalVariableCheck(GvKey("EntryDay")))  g_lastEntryDay = (int)GlobalVariableGet(GvKey("EntryDay"));
   if(GlobalVariableCheck(GvKey("StopPx")))    g_stopPrice    = GlobalVariableGet(GvKey("StopPx"));
   if(GlobalVariableCheck(GvKey("SarEp")))     g_sarEp        = GlobalVariableGet(GvKey("SarEp"));
   if(GlobalVariableCheck(GvKey("SarAf")))     g_sarAf        = GlobalVariableGet(GvKey("SarAf"));

   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0) EvaluateStrategyOnClosedBars();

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
      g_peakReady      = false;
      if(savedPid == pid && GlobalVariableCheck(GvKey("PeakFav")))
      {
         double sp = GlobalVariableGet(GvKey("PeakFav"));
         g_peakReady = (GlobalVariableGet(GvKey("PeakReady")) > 0.5);
         if(g_peakReady)
            g_peakFav = (g_lastPosSign > 0) ? MathMax(g_peakFav, sp) : MathMin(g_peakFav, sp);
      }
      if(g_stopPrice <= 0.0 && g_atr > 0.0)
         g_stopPrice = ep - (double)g_lastPosSign * InpExitWidth * g_atr;
      if(g_sarEp <= 0.0) g_sarEp = ep;
      if(g_sarAf < 0.01 || g_sarAf > 0.10) g_sarAf = 0.01;
   }

   g_initialized = true;
   SaveState();
   RenderStatusDashboard();
   PrintFormat("[AuLab W3Mtf8hRvi v1.0] Ready %s %s | ATR=%d Width=%.1f | Magic=%I64u",
               _Symbol, EnumToString(InpTimeframe), InpAtrPeriod, InpExitWidth, InpMagicNumber);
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
      g_pendingExit = false; g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0.0; g_peakReady = false; g_stopPrice = 0.0;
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
            if(!g_indReady && g_lastBarTime > 0) EvaluateStrategyOnClosedBars();
            RenderStatusDashboard();
         }
      }
      return;
   }

   if(!EvaluateStrategyOnClosedBars()) return;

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
      g_peakReady      = false;
      if(posSign != 0)
      {
         g_stopPrice = entryPx - (double)posSign * InpExitWidth * g_atr;
         g_sarEp     = entryPx;
         g_sarAf     = 0.01;
      }
   }

   bool isPreFill = (g_entryBarTime > 0 && barTime < g_entryBarTime);
   g_lastBarTime = barTime;
   if(isPreFill || !g_macroSealedNow) { SaveState(); RenderStatusDashboard(); return; }

   // 1. Evaluate exit logic (1:1 builtin_mtf_8h_ehlers_rvi_sar)
   if(posSign != 0)
   {
      double favorable    = (posSign > 0) ? g_macroHigh : g_macroLow;
      double adverse      = (posSign > 0) ? g_macroLow  : g_macroHigh;
      double priorAdverse = (posSign > 0) ? g_macroPrevLow : g_macroPrevHigh;
      if((double)posSign * (g_macroClose - g_stopPrice) <= 0.0)
      {
         if(!CloseAllEaPositions("W3Mtf8hRvi_slow_sar")) g_pendingExit = true;
         else { g_lastPosSign = 0; g_posIdent = 0; g_stopPrice = 0.0; }
         SaveState();
         RenderStatusDashboard();
         return;
      }
      if((double)posSign * (favorable - g_sarEp) > 0.0)
      {
         g_sarEp = favorable;
         g_sarAf = MathMin(0.10, g_sarAf + 0.01);
      }
      double proj = g_stopPrice + g_sarAf * (g_sarEp - g_stopPrice);
      g_stopPrice = (posSign > 0)
                    ? MathMin(proj, MathMin(adverse, priorAdverse))
                    : MathMax(proj, MathMax(adverse, priorAdverse));
      SyncHardStop(posSign, g_stopPrice);
   }

   // 2. Entry signal (1:1 builtin_mtf_8h_ehlers_rvi_sar, flat-only)
   int dir = g_lastSignalDir;
   int dayKey = XauTradingDayKey(barTime);
   bool dayAllowed = (!InpOneEntryPerDay || dayKey != g_lastEntryDay);
   if(posSign == 0 && dir != 0 && dayAllowed && g_effRiskPct > 0.0)
   {
      double lots = CalcOrderLots(g_atr, g_effRiskPct, g_convictionMult);
      if(lots > 0.0)
      {
         if(OpenDirection(dir, lots, "W3Mtf8hRvi"))
            g_lastEntryDay = dayKey;
      }
   }

   SaveState();
   RenderStatusDashboard();
}
//+------------------------------------------------------------------+
