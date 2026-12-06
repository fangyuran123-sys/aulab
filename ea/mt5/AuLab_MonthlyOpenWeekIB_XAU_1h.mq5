//+------------------------------------------------------------------+
//|                                   AuLab_MonthlyOpenWeekIB_XAU_1h.mq5
//|   1:1 port of AuLab builtin_monthly_open_week_ib
//|   每月前5个完整XAU交易日构筑月度IB + 首次收盘破位 + IAR逆波动定仓
//|   IAR 逆波动分位定仓 + 每日限1笔 + 5L/5S 对称收盘吊灯 + 暗色HUD + Magic隔离
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "AuLab Monthly Opening-Week IB XAU H1 (Sh 1.246 / PF 2.10 / 7/7正年 / 4所全正)"

#include <Trade/Trade.mqh>

//--- 仓位与周期设置
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input bool            InpUseAtrSizing          = true;         // true=按ATR动态风险定仓(复利); false=固定手数
input bool            InpUseIarSizing          = true;         // true=IAR逆ATR分位定仓[0.5x~1.5x]; false=恒定风险%
input double          InpRiskPctPerAtr         = 0.25;         // 基准每1倍ATR风险占净值(%) (默认 0.25%)
input double          InpFixedLots             = 0.04;         // 固定下单手数 (仅关闭动态定仓时生效)
input double          InpMaxLots               = 1.00;         // 单笔动态下单最大手数上限

//--- 风控参数 (1:1 builtin_monthly_open_week_ib)
input int             InpAtrPeriod             = 14;           // 风控 Wilder ATR 周期
input double          InpTrailAtr              = 5.0;          // 吊灯追踪 ATR 倍数 (默认 5.0)
input double          InpShortTrailMult        = 1.0;          // 空头距离系数 (1.0=对称5L/5S; 0.6=非对称5L/3S)
input bool            InpOneEntryPerDay        = false;         // 每个 XAU 交易日最多入场 1 次

//--- 实盘执行、账户隔离与图表看板
input ulong           InpMagicNumber           = 202632;       // EA Magic号 (0=Netting全仓; >0=锁仓Magic隔离)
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
double                  g_sarAf          = 0.02;
bool                    g_pendingExit    = false;

//--- Latest evaluated indicator & signal snapshot (recomputed causally on closed bars)
bool                    g_indReady       = false;
double                  g_atr            = 0.0;
double                  g_effRiskPct     = 0.25;
int                     g_lastSignalDir  = 0;
int                     g_stTrend        = 0;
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
   return StringFormat("AuLab_%s_%I64d_%s_MonthIB_%I64u_%s",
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
//| XAU Trading Day key (NY 17:00 / UTC+2 rollover approximation)    |
//+------------------------------------------------------------------+
int XauTradingDayKey(const datetime barTimeServer)
{
   long gmtOffset = (long)TimeCurrent() - (long)TimeGMT();
   // In Strategy Tester TimeGMT()==TimeCurrent(); default to UTC rollover (+2h shift for NY 17:00).
   datetime utcApprox = (MathAbs(gmtOffset) <= 43200) ? (datetime)((long)barTimeServer - gmtOffset) : barTimeServer;
   datetime shifted = utcApprox + 2 * 3600; // 22:00 UTC starts next XAU Trading Day
   MqlDateTime dt;
   TimeToStruct(shifted, dt);
   return dt.year * 10000 + dt.mon * 100 + dt.day;
}

//+------------------------------------------------------------------+
//| Lot sizing (1:1 atr_unit_size + IAR midrank scaling)             |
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

double CalcOrderLots(const double atrVal, const double riskPct)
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
//| Shared causal Wilder ATR & IAR midrank helpers                   |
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

double CalcIarRiskPctFromAtr(const double &atrArr[], const int n)
{
   if(!InpUseIarSizing) return InpRiskPctPerAtr;
   if(n < 102) return 0.0;
   double cur = atrArr[n - 1];
   if(cur <= 1e-12) return 0.0;
   int valid = 0;
   double rankSum = 0.0;
   for(int i = n - 2; i >= 0 && valid < 100; i--)
   {
      if(atrArr[i] > 1e-12)
      {
         if(atrArr[i] < cur) rankSum += 1.0;
         else if(MathAbs(atrArr[i] - cur) <= 1e-12) rankSum += 0.5;
         valid++;
      }
   }
   if(valid < 100) return 0.0;
   double rank = rankSum / 100.0;
   return InpRiskPctPerAtr * (1.5 - rank);
}

double CalcTrueRangeAt(const double &highs[], const double &lows[], const double &closes[], const int idx)
{
   double hl = highs[idx] - lows[idx];
   if(idx <= 0) return hl;
   return MathMax(hl, MathMax(MathAbs(highs[idx] - closes[idx - 1]), MathAbs(lows[idx] - closes[idx - 1])));
}

double CalcVarianceRatio4(const double &closes[], const int endIdx)
{
   if(endIdx < 48) return 0.0;
   double r1[48];
   double sumR = 0.0;
   for(int k = 0; k < 48; k++)
   {
      double c0 = closes[endIdx - 48 + k];
      double c1 = closes[endIdx - 47 + k];
      if(c0 <= 0.0 || c1 <= 0.0) return 0.0;
      r1[k] = MathLog(c1 / c0);
      sumR += r1[k];
   }
   double mean1 = sumR / 48.0;
   double ss1 = 0.0;
   for(int k = 0; k < 48; k++) ss1 += (r1[k] - mean1) * (r1[k] - mean1);
   double var1 = ss1 / 47.0;
   if(var1 <= 1e-18) return 0.0;

   double drift4 = 4.0 * mean1;
   double ss4 = 0.0;
   for(int k = 0; k < 45; k++)
   {
      double r4 = MathLog(closes[endIdx - 44 + k] / closes[endIdx - 48 + k]) - drift4;
      ss4 += r4 * r4;
   }
   double denom = 4.0 * 45.0 * (1.0 - 4.0 / 48.0);
   double var4 = ss4 / denom;
   return var4 / var1;
}

//+------------------------------------------------------------------+
//| Strategy-specific causal evaluation (1:1 builtin_monthly_open_week_ib)
//+------------------------------------------------------------------+
bool EvaluateStrategyOnClosedBars()
{
   int need = 800;
   MqlRates rates[];
   ArraySetAsSeries(rates, false);
   int copied = CopyRates(_Symbol, InpTimeframe, 1, need, rates);
   if(copied < 180) { g_indReady = false; return false; }

   double highs[], lows[], closes[];
   ArrayResize(highs, copied); ArrayResize(lows, copied); ArrayResize(closes, copied);
   for(int i = 0; i < copied; i++)
   { highs[i] = rates[i].high; lows[i] = rates[i].low; closes[i] = rates[i].close; }

   double atrArr[];
   if(!BuildWilderAtrArray(highs, lows, closes, copied, InpAtrPeriod, atrArr)) { g_indReady = false; return false; }
   int last = copied - 1;
   double atr = atrArr[last];
   if(atr <= 1e-12) { g_indReady = false; return false; }

   double riskPct = CalcIarRiskPctFromAtr(atrArr, copied);

   int curDay = -1;
   bool startedBoundary = false;
   double curDHi = 0.0, curDLo = 0.0;
   int curMonth = -1;
   bool fullMonth = false;
   double weekHi[5], weekLo[5];
   int weekCount = 0;
   bool hasLevels = false;
   double ibUpper = 0.0, ibLower = 0.0;

   for(int i = 0; i < copied; i++)
   {
      int dkey = XauTradingDayKey(rates[i].time);
      int mkey = dkey / 100;
      bool hasSealed = false;
      double sHi = 0.0, sLo = 0.0;
      if(dkey == curDay)
      {
         if(rates[i].high > curDHi) curDHi = rates[i].high;
         if(rates[i].low  < curDLo) curDLo = rates[i].low;
      }
      else
      {
         if(startedBoundary && curDay > 0) { hasSealed = true; sHi = curDHi; sLo = curDLo; }
         startedBoundary = (curDay > 0);
         curDay = dkey;
         curDHi = rates[i].high;
         curDLo = rates[i].low;
      }
      if(mkey != curMonth)
      {
         fullMonth = (curMonth > 0);
         curMonth = mkey;
         weekCount = 0;
         hasLevels = false;
      }
      else if(fullMonth && hasSealed && weekCount < 5)
      {
         weekHi[weekCount] = sHi;
         weekLo[weekCount] = sLo;
         weekCount++;
         if(weekCount == 5)
         {
            ibUpper = weekHi[0]; ibLower = weekLo[0];
            for(int k = 1; k < 5; k++)
            {
               if(weekHi[k] > ibUpper) ibUpper = weekHi[k];
               if(weekLo[k] < ibLower) ibLower = weekLo[k];
            }
            hasLevels = true;
         }
      }
   }

   int sig = 0;
   if(hasLevels && last >= 1)
   {
      double prevC = closes[last - 1];
      double c = closes[last];
      if(prevC <= ibUpper && c > ibUpper) sig = 1;
      else if(prevC >= ibLower && c < ibLower) sig = -1;
   }

   g_atr = atr;
   g_effRiskPct = riskPct;
   g_lastSignalDir = sig;
   g_line1 = hasLevels ? ibUpper : 0.0;
   g_line2 = hasLevels ? ibLower : 0.0;
   g_indReady = true;
   g_statusLine1 = (sig > 0) ? "🚀 月首周 IB 首次上破做多" : ((sig < 0) ? "🚀 月首周 IB 首次下破做空" : (hasLevels ? "⏳ 监控当月首周 IB 突破" : StringFormat("⏳ 正在收集当月首周IB (%d/5日)", weekCount)));
   g_statusLine2 = hasLevels ? StringFormat("当月首周 IB: [%.2f ~ %.2f]  |  现收: %.2f", ibLower, ibUpper, closes[last]) : "等待当月前 5 个完整交易日封闭";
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
         PrintFormat("[AuLab MonthIB] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab MonthIB] Closed #%I64u (%s)", ticket, reason);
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

double EffectiveWidthAtr(const int side)
{
   return InpTrailAtr * ((side > 0) ? 1.0 : InpShortTrailMult);
}

bool OpenDirection(const int dir, const double lots, const string tag)
{
   if(lots <= 0.0) return false;
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
   { PrintFormat("[AuLab MonthIB] Spread %d > %d, skip %s", SymbolInfoInteger(_Symbol, SYMBOL_SPREAD), InpMaxSpreadPoints, tag); return false; }

   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   MqlTradeRequest req; MqlTradeCheckResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL; req.symbol = _Symbol; req.volume = lots; req.type = otype;
   req.price = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   req.magic = InpMagicNumber; req.deviation = InpSlippagePoints; req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   { PrintFormat("[AuLab MonthIB] OrderCheck blocked: %u (%s)", res.retcode, res.comment); return false; }

   bool sent = (dir > 0) ? g_trade.Buy(lots, _Symbol, 0, 0, 0, tag) : g_trade.Sell(lots, _Symbol, 0, 0, 0, tag);
   if(!sent)
   { PrintFormat("[AuLab MonthIB] Order failed: %u (%s)", g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription()); return false; }

   double ep; datetime eo; ulong pid;
   g_lastPosSign    = GetEaPosition(ep, eo, pid);
   g_posIdent       = pid;
   g_entryPx        = (ep > 0) ? ep : req.price;
   g_entryExactTime = (eo > 0) ? eo : TimeCurrent();
   g_entryBarTime   = BarOpenOf(g_entryExactTime);
   g_peakFav        = g_entryPx;
   g_peakReady      = false;
   g_signalAtr      = g_atr;
   g_stopPrice      = g_entryPx - (double)dir * EffectiveWidthAtr(dir) * g_atr;
   g_sarEp          = g_entryPx;
   g_sarAf          = 0.02;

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
   return StringFormat("AuLabMonthIB_%I64u_", InpMagicNumber);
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
   double w = g_atr * EffectiveWidthAtr(posSign);
   double ref = g_peakReady ? g_peakFav : g_entryPx;
   return (posSign > 0) ? (ref - w) : (ref + w);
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
               StringFormat("月度首周初始平衡突破 吊灯止损 %.2f", stopPx));
   UpsertHLine(pfx + "RefLine1", InpShowChartLines && g_indReady && g_line1 > 0.0, g_line1,
               clrDeepSkyBlue, STYLE_SOLID, 1, StringFormat("月首周IB上沿 %.2f", g_line1));
   UpsertHLine(pfx + "RefLine2", InpShowChartLines && g_indReady && g_line2 > 0.0, g_line2,
               clrMediumOrchid, STYLE_DOT, 1, StringFormat("月首周IB下沿 %.2f", g_line2));

   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   bool isHedgeAcct = (AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING);
   string modeTag = (InpMagicNumber > 0) ? StringFormat("锁仓隔离 Magic:%I64u", InpMagicNumber) : (isHedgeAcct ? "⚠锁仓账Magic=0" : "净持仓模式");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx + "Hud_");
      Comment(StringFormat("AuLab 月度首周初始平衡突破 %s (%s) | %s | %s | 现价:%.2f | 倒计时:%s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, g_statusLine1, bid, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Hud_Bg", 14, 24, 540, 178);
   color titleClr = (InpMagicNumber == 0 && isHedgeAcct) ? clrOrangeRed : clrWhite;
   UpsertHudLabel(pfx + "Hud_Title", 26, 32,
                  StringFormat("AuLab 月度首周初始平衡突破 · 🏆 7/7年全正 · 4所全赚  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  titleClr, 9, true);

   color sigClr = (g_lastSignalDir > 0) ? clrLimeGreen : ((g_lastSignalDir < 0) ? clrTomato : clrGold);
   UpsertHudLabel(pfx + "Hud_R1", 26, 58, g_statusLine1, sigClr, 9, true);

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
      double nextLots = CalcOrderLots(g_atr, g_effRiskPct > 0.0 ? g_effRiskPct : InpRiskPctPerAtr);
      UpsertHudLabel(pfx + "Hud_R2", 26, 82,
                     StringFormat("持仓: 空仓待机  |  现价: %.2f  |  下次预估下单: %.2f手", bid, nextLots),
                     clrSilver, 9);
   }

   UpsertHudLabel(pfx + "Hud_R3", 26, 106, g_statusLine2, clrDeepSkyBlue, 9);

   string szTag = InpUseAtrSizing
                  ? StringFormat("IAR定仓(当期%.3f%%/ATR, 上限%.2f手)", g_effRiskPct, InpMaxLots)
                  : StringFormat("固定手数(%.2f手)", InpFixedLots);
   UpsertHudLabel(pfx + "Hud_R4", 26, 130,
                  StringFormat("仓位: %s  |  ATR(%d): %.2f  |  离场: 吊灯止损", szTag, InpAtrPeriod, g_atr),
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
   if(InpAtrPeriod < 2 || InpTrailAtr <= 0.0 || InpShortTrailMult <= 0.0)
   { Alert("[AuLab MonthIB] 参数无效，请检查 ATR 与离场参数。"); return INIT_PARAMETERS_INCORRECT; }
   if(!InpUseAtrSizing && !ValidateFixedLots(InpFixedLots))
   { Alert(StringFormat("[AuLab MonthIB] %s 不支持固定 %.2f 手", _Symbol, InpFixedLots)); return INIT_PARAMETERS_INCORRECT; }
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
         g_stopPrice = ep - (double)g_lastPosSign * EffectiveWidthAtr(g_lastPosSign) * g_atr;
      if(g_sarEp <= 0.0) g_sarEp = ep;
      if(g_sarAf < 0.02 || g_sarAf > 0.20) g_sarAf = 0.02;
   }

   g_initialized = true;
   SaveState();
   RenderStatusDashboard();
   PrintFormat("[AuLab MonthIB v1.0] Ready %s %s | ATR=%d Width=%.1f | IAR=%s Magic=%I64u",
               _Symbol, EnumToString(InpTimeframe), InpAtrPeriod, InpTrailAtr,
               InpUseIarSizing ? "ON" : "OFF", InpMagicNumber);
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
   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
   double high2   = iHigh(_Symbol, InpTimeframe, 2);
   double low2    = iLow(_Symbol, InpTimeframe, 2);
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
         g_stopPrice = entryPx - (double)posSign * EffectiveWidthAtr(posSign) * g_atr;
         g_sarEp     = entryPx;
         g_sarAf     = 0.02;
      }
   }

   bool isPreFill = (g_entryBarTime > 0 && barTime < g_entryBarTime);
   g_lastBarTime = barTime;
   if(isPreFill) { SaveState(); RenderStatusDashboard(); return; }

   // 1. Evaluate exit logic (1:1 builtin_monthly_open_week_ib)
   if(posSign != 0)
   {
      if(!g_peakReady)
      {
         g_peakFav   = closePx;
         g_peakReady = true;
      }
      else
      {
         g_peakFav = (posSign > 0) ? MathMax(g_peakFav, closePx) : MathMin(g_peakFav, closePx);
      }
      double retreat  = (double)posSign * (g_peakFav - closePx);
      double stopDist = g_atr * EffectiveWidthAtr(posSign);
      if(retreat >= stopDist)
      {
         if(!CloseAllEaPositions("MonthIB_chandelier")) g_pendingExit = true;
         else { g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0.0; g_peakReady = false; }
         SaveState();
         RenderStatusDashboard();
         return;
      }
      double sl = (posSign > 0) ? (g_peakFav - stopDist) : (g_peakFav + stopDist);
      SyncHardStop(posSign, sl);
   }

   // 2. Entry / reverse signal (1:1 builtin_monthly_open_week_ib)
   int dir = g_lastSignalDir;
   int dayKey = XauTradingDayKey(barTime);
   bool dayAllowed = (!InpOneEntryPerDay || dayKey != g_lastEntryDay);
   if(dir != 0 && dir * posSign <= 0 && dayAllowed && g_effRiskPct > 0.0)
   {
      double lots = CalcOrderLots(g_atr, g_effRiskPct);
      if(lots > 0.0)
      {
         bool ok = true;
         if(posSign != 0 && dir * posSign < 0)
            ok = CloseAllEaPositions("MonthIB_reverse");
         if(ok && OpenDirection(dir, lots, "MonthIB"))
            g_lastEntryDay = dayKey;
         else if(!ok)
            g_pendingExit = true;
      }
   }

   SaveState();
   RenderStatusDashboard();
}
//+------------------------------------------------------------------+
