//+------------------------------------------------------------------+
//|                                   AuLab_KalmanHurst_XAU_1h.mq5   |
//|     1:1 port of AuLab builtin_kalman_hurst_regime (1h default)   |
//|  2-state Kalman Filter + R/S Hurst Regime + Chandelier Re-entry  |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "Kalman 卡尔曼状态滤波 + Hurst 市场状态切换 (1h · 固定0.04手)"

#include <Trade/Trade.mqh>

//--- Input parameters (1:1 AuLab builtin_kalman_hurst_regime)
input double          InpLots                  = 0.04;         // 固定下单手数
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input int             InpHurstPeriod           = 72;           // Hurst 状态窗口
input double          InpProcessNoise          = 0.06;         // 卡尔曼响应灵敏度
input double          InpHurstTrend            = 0.50;         // 趋势态 Hurst 下限
input double          InpHurstMr               = 0.44;         // 震荡态 Hurst 上限
input double          InpZTrend                = 0.6;          // 趋势触发 Z-score
input double          InpZMr                   = 0.0;          // 震荡回归 Z-score (0=震荡休眠)
input int             InpAtrPeriod             = 14;           // Wilder ATR 周期
input double          InpStopMult              = 4.5;          // 吊灯止损 ATR 倍数
input int             InpReentryBars           = 10;           // 同向重入冷却根数
input ulong           InpMagicNumber           = 202604;       // EA Magic号 (0=Netting单EA管理全仓; >0按Magic隔离)
input bool            InpBrokerHardStop        = false;        // false=按K线收盘触发吊灯(与回测一致); true=同步服务端硬止损
input int             InpMaxSpreadPoints       = 80;           // 实盘最大允许点差 (Points, 0=不限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示图表暗色状态面板 (false=简洁文字)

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
double                  g_peakFav        = 0.0;
bool                    g_pendingExit    = false;
datetime                g_exitLongTime   = 0;
datetime                g_exitShortTime  = 0;

// Kalman + ATR incremental state
bool                    g_indReady       = false;
datetime                g_indLastBar     = 0;
double                  g_wilderAtr      = 0.0;
bool                    g_kfInit         = false;
double                  g_kfX            = 0.0;
double                  g_kfV            = 0.0;
double                  g_p00            = 1.0;
double                  g_p01            = 0.0;
double                  g_p11            = 1.0;
double                  g_lastZ          = 0.0;
double                  g_lastHurst      = 0.5;

//+//----------------------------------------------------------------+
//| State persistence (isolated Live vs Strategy Tester & Magic)     |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_KH_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

void SaveState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("PosIdent"),  (double)g_posIdent);
   GlobalVariableSet(GvKey("LastSign"),  (double)g_lastPosSign);
   GlobalVariableSet(GvKey("PeakFav"),   g_peakFav);
   GlobalVariableSet(GvKey("PendingEx"), g_pendingExit ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("ExitLong"),  (double)g_exitLongTime);
   GlobalVariableSet(GvKey("ExitShort"), (double)g_exitShortTime);
}

//+//----------------------------------------------------------------+
//| Symbol / Lot / Filling checks                                    |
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

//+//----------------------------------------------------------------+
//| Kalman Filter + Rolling R/S Hurst (1:1 Backtrader indicator)     |
//+------------------------------------------------------------------+
void StepKalman(const double closePx, const double atrRaw)
{
   double atrVal = MathMax(1e-6, atrRaw);
   if(!g_kfInit)
   {
      g_kfX    = closePx;
      g_kfV    = 0.0;
      g_p00    = atrVal * atrVal;
      g_p01    = 0.0;
      g_p11    = MathPow(atrVal * 0.25, 2);
      g_kfInit = true;
   }

   double xPred = g_kfX + g_kfV;
   double vPred = 0.98 * g_kfV;
   double qPos  = MathPow(atrVal * InpProcessNoise, 2);
   double qVel  = qPos * 0.25;
   double p00   = g_p00 + 2.0 * 0.98 * g_p01 + (0.98 * 0.98) * g_p11 + qPos;
   double p01   = 0.98 * (g_p01 + 0.98 * g_p11);
   double p11   = (0.98 * 0.98) * g_p11 + qVel;

   double rObs  = atrVal * atrVal;
   double innov = closePx - xPred;
   double sVar  = MathMax(1e-12, p00 + rObs);
   double k0    = p00 / sVar;
   double k1    = p01 / sVar;

   g_kfX = xPred + k0 * innov;
   g_kfV = vPred + k1 * innov;
   g_p00 = (1.0 - k0) * p00;
   g_p01 = (1.0 - k0) * p01;
   g_p11 = MathMax(1e-12, p11 - k1 * p01);
   g_lastZ = innov / MathSqrt(sVar);
}

double ComputeRsHurst(const double &closes[], const int endIdx, const int hPeriod)
{
   int n = hPeriod;
   if(n < 24 || endIdx - n < 0) return 0.5;

   double rets[];
   ArrayResize(rets, n);
   double rMin = 1e18, rMax = -1e18;
   for(int k = 0; k < n; k++)
   {
      double cPrev = closes[endIdx - n + k];
      double cCur  = closes[endIdx - n + k + 1];
      if(cPrev <= 0.0) return 0.5;
      double r = (cCur - cPrev) / cPrev;
      rets[k] = r;
      if(r < rMin) rMin = r;
      if(r > rMax) rMax = r;
   }
   if((rMax - rMin) <= 1e-12) return 0.5;

   int lags[3];
   lags[0] = MathMax(8, n / 4);
   lags[1] = MathMax(12, n / 2);
   lags[2] = n;

   double xs[3], ys[3];
   int pts = 0;
   for(int li = 0; li < 3; li++)
   {
      int lag = lags[li];
      int blocks = n / lag;
      if(blocks < 1) continue;

      double rsSum = 0.0;
      int rsCnt = 0;
      for(int b = 0; b < blocks; b++)
      {
         int start = b * lag;
         double mean = 0.0;
         for(int j = 0; j < lag; j++) mean += rets[start + j];
         mean /= (double)lag;

         double var = 0.0;
         for(int j = 0; j < lag; j++)
         {
            double d = rets[start + j] - mean;
            var += d * d;
         }
         double std = MathSqrt(var / (double)lag);
         if(std <= 1e-12) continue;

         double cum = 0.0, cMin = 0.0, cMax = 0.0;
         for(int j = 0; j < lag; j++)
         {
            cum += rets[start + j] - mean;
            if(j == 0) { cMin = cum; cMax = cum; }
            else
            {
               if(cum < cMin) cMin = cum;
               if(cum > cMax) cMax = cum;
            }
         }
         double rng = cMax - cMin;
         if(rng > 0.0)
         {
            rsSum += rng / std;
            rsCnt++;
         }
      }
      if(rsCnt > 0)
      {
         xs[pts] = MathLog((double)lag);
         ys[pts] = MathLog(rsSum / (double)rsCnt);
         pts++;
      }
   }

   if(pts < 2) return 0.5;
   double mx = 0.0, my = 0.0;
   for(int i = 0; i < pts; i++) { mx += xs[i]; my += ys[i]; }
   mx /= (double)pts;
   my /= (double)pts;

   double num = 0.0, den = 0.0;
   for(int i = 0; i < pts; i++)
   {
      double dx = xs[i] - mx;
      num += dx * (ys[i] - my);
      den += dx * dx;
   }
   if(den <= 1e-12) return 0.5;
   double slope = num / den;
   return MathMax(0.05, MathMin(0.95, slope));
}

bool UpdateIndicators(const datetime barOpenTime)
{
   if(g_indReady && barOpenTime <= g_indLastBar) return true;

   int hPeriod = MathMax(24, InpHurstPeriod);
   int aPeriod = MathMax(2, InpAtrPeriod);
   int minPeriod = MathMax(hPeriod + 1, aPeriod + 2);

   if(!g_indReady)
   {
      int avail = iBars(_Symbol, InpTimeframe);
      int count = MathMin(avail - 1, 5000);
      if(count < minPeriod + 1) return false;

      datetime times[]; double highs[], lows[], closes[];
      ArraySetAsSeries(times, false); ArraySetAsSeries(highs, false);
      ArraySetAsSeries(lows, false);  ArraySetAsSeries(closes, false);
      if(CopyTime(_Symbol, InpTimeframe, 1, count, times) != count ||
         CopyHigh(_Symbol, InpTimeframe, 1, count, highs) != count ||
         CopyLow(_Symbol, InpTimeframe, 1, count, lows) != count ||
         CopyClose(_Symbol, InpTimeframe, 1, count, closes) != count)
         return false;

      double trSum = 0.0;
      for(int i = 1; i <= aPeriod; i++)
         trSum += MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
      double atr = trSum / (double)aPeriod;

      g_kfInit = false;
      int startKf = minPeriod - 1;
      for(int i = aPeriod + 1; i < count; i++)
      {
         double tr = MathMax(highs[i] - lows[i], MathMax(MathAbs(highs[i] - closes[i - 1]), MathAbs(lows[i] - closes[i - 1])));
         atr = ((aPeriod - 1.0) * atr + tr) / (double)aPeriod;
         if(i >= startKf) StepKalman(closes[i], atr);
      }

      g_wilderAtr  = atr;
      g_lastHurst  = ComputeRsHurst(closes, count - 1, hPeriod);
      g_indLastBar = times[count - 1];
      g_indReady   = true;
      return true;
   }

   double highs[], lows[], closes[];
   ArraySetAsSeries(highs, false); ArraySetAsSeries(lows, false); ArraySetAsSeries(closes, false);
   int need = hPeriod + 1;
   if(CopyHigh(_Symbol, InpTimeframe, 1, 2, highs) != 2 ||
      CopyLow(_Symbol, InpTimeframe, 1, 2, lows) != 2 ||
      CopyClose(_Symbol, InpTimeframe, 1, need, closes) != need)
      return false;

   double tr = MathMax(highs[1] - lows[1], MathMax(MathAbs(highs[1] - closes[need - 2]), MathAbs(lows[1] - closes[need - 2])));
   g_wilderAtr  = ((aPeriod - 1.0) * g_wilderAtr + tr) / (double)aPeriod;
   StepKalman(closes[need - 1], g_wilderAtr);
   g_lastHurst  = ComputeRsHurst(closes, need - 1, hPeriod);
   g_indLastBar = barOpenTime;
   return true;
}

//+//----------------------------------------------------------------+
//| Position helpers, close, preflight & broker hard stop sync       |
//+------------------------------------------------------------------+
bool MatchesEaPosition(const ulong ticket)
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

int GetEaPosition(double &avgEntry, datetime &earliestOpen, ulong &posIdent)
{
   double netVol = 0, wPx = 0, absVol = 0;
   avgEntry = 0; earliestOpen = 0; posIdent = 0;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(!MatchesEaPosition(ticket)) continue;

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
      if(!MatchesEaPosition(ticket)) continue;
      if(!g_trade.PositionClose(ticket))
         PrintFormat("[AuLab KalmanHurst] Close failed #%I64u: %u (%s)", ticket, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("[AuLab KalmanHurst] Closed #%I64u (%s)", ticket, reason);
   }
   double ep; datetime eo; ulong pid;
   return (GetEaPosition(ep, eo, pid) == 0);
}

bool OpenDirection(const int dir, const string tag)
{
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
   { PrintFormat("[AuLab KalmanHurst] Spread %d > %d, skip %s", SymbolInfoInteger(_Symbol, SYMBOL_SPREAD), InpMaxSpreadPoints, tag); return false; }

   ENUM_ORDER_TYPE otype = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   MqlTradeRequest req; MqlTradeCheckResult res;
   ZeroMemory(req); ZeroMemory(res);
   req.action = TRADE_ACTION_DEAL; req.symbol = _Symbol; req.volume = InpLots; req.type = otype;
   req.price = (dir > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   req.magic = InpMagicNumber; req.deviation = InpSlippagePoints; req.comment = tag; req.type_filling = g_fillingMode;
   if(!OrderCheck(req, res))
   { PrintFormat("[AuLab KalmanHurst] OrderCheck blocked: %u (%s)", res.retcode, res.comment); return false; }

   bool sent = (dir > 0) ? g_trade.Buy(InpLots, _Symbol, 0, 0, 0, tag) : g_trade.Sell(InpLots, _Symbol, 0, 0, 0, tag);
   if(!sent)
   { PrintFormat("[AuLab KalmanHurst] Order failed: %u (%s)", g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription()); return false; }

   double ep; datetime eo; ulong pid;
   g_lastPosSign    = GetEaPosition(ep, eo, pid);
   g_posIdent       = pid;
   g_entryExactTime = (eo > 0) ? eo : TimeCurrent();
   g_entryBarTime   = BarOpenOf(g_entryExactTime);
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
      if(!MatchesEaPosition(t)) continue;
      double curSL = PositionGetDouble(POSITION_SL), curTP = PositionGetDouble(POSITION_TP);
      if(freezeDist > 0 && curSL > 0 && MathAbs(refPx - curSL) <= freezeDist) continue;
      if(MathAbs(curSL - sl) <= pt * 2.0) continue;
      g_trade.PositionModify(t, sl, curTP);
   }
}

//+//----------------------------------------------------------------+
//| Lifecycle: OnInit / OnDeinit / OnTick                            |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpHurstPeriod < 24 || InpAtrPeriod < 2 || InpProcessNoise <= 0 || InpStopMult <= 0 || InpReentryBars < 0)
   { Alert("[AuLab KalmanHurst] 参数无效：Hurst周期>=24，ATR>=2，灵敏度与止损倍数须>0。"); return INIT_PARAMETERS_INCORRECT; }
   if(!ValidateFixedLots(InpLots))
   { Alert(StringFormat("[AuLab KalmanHurst] %s 不支持固定 %.2f 手", _Symbol, InpLots)); return INIT_PARAMETERS_INCORRECT; }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   if(GlobalVariableCheck(GvKey("PosIdent")))  g_posIdent      = (ulong)GlobalVariableGet(GvKey("PosIdent"));
   if(GlobalVariableCheck(GvKey("PendingEx"))) g_pendingExit   = (GlobalVariableGet(GvKey("PendingEx")) > 0.5);
   if(GlobalVariableCheck(GvKey("ExitLong")))  g_exitLongTime  = (datetime)GlobalVariableGet(GvKey("ExitLong"));
   if(GlobalVariableCheck(GvKey("ExitShort"))) g_exitShortTime = (datetime)GlobalVariableGet(GvKey("ExitShort"));

   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0) UpdateIndicators(g_lastBarTime);

   double ep; datetime eo; ulong pid;
   g_lastPosSign = GetEaPosition(ep, eo, pid);
   if(g_lastPosSign != 0)
   {
      ulong savedPid   = g_posIdent;
      g_posIdent       = pid;
      g_entryExactTime = eo;
      g_entryBarTime   = BarOpenOf(eo);
      g_peakFav        = ep;
      if(savedPid == pid && GlobalVariableCheck(GvKey("PeakFav")))
      {
         double savedP = GlobalVariableGet(GvKey("PeakFav"));
         g_peakFav = (g_lastPosSign > 0) ? MathMax(g_peakFav, savedP) : MathMin(g_peakFav, savedP);
      }
   }

   g_initialized = true;
   SaveState();
   RenderStatusComment(g_lastPosSign, ep);
   PrintFormat("[AuLab KalmanHurst v1.0] Ready %s %s | H=%d Q=%.2f Htr=%.2f Ztr=%.2f Trail=%.1f | Lots=%.2f Magic=%I64u",
               _Symbol, EnumToString(InpTimeframe), InpHurstPeriod, InpProcessNoise, InpHurstTrend, InpZTrend, InpStopMult, InpLots, InpMagicNumber);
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
   return StringFormat("AuLabKH_%I64u_", InpMagicNumber);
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

void RenderStatusComment(const int posSign, const double entryPx)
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
      Comment(StringFormat("AuLab Kalman+Hurst %s (%s) | %s | 现价: %.2f | 倒计时: %s",
                           _Symbol, EnumToString(InpTimeframe), modeTag, bid, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Bg", 14, 24, 465, 174);
   UpsertHudLabel(pfx + "Title", 26, 32,
                  StringFormat("AuLab Kalman+Hurst 状态切换  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  clrWhite, 9, true);

   if(!g_indReady)
   {
      UpsertHudLabel(pfx + "R1", 26, 58, "状态: 正在预热历史 K 线与卡尔曼滤波器...", clrGold, 9, true);
      UpsertHudLabel(pfx + "R2", 26, 82, StringFormat("持仓: %s  |  现价: %.2f", posSign > 0 ? "多单" : (posSign < 0 ? "空单" : "空仓"), bid), clrSilver, 9);
      UpsertHudLabel(pfx + "R3", 26, 106, StringFormat("点差: %d/%d  |  K线倒计时: %s", spread, InpMaxSpreadPoints, cd), clrSilver, 9);
      ChartRedraw(0);
      return;
   }

   bool isTrend = (g_lastHurst >= InpHurstTrend);
   bool isMr = (InpZMr > 0 && g_lastHurst <= InpHurstMr);
   string regimeStr = isTrend ? StringFormat("市场状态: 趋势态 (Hurst=%.3f >= %.2f，顺势跟踪)", g_lastHurst, InpHurstTrend)
                    : (isMr ? StringFormat("市场状态: 震荡态 (Hurst=%.3f <= %.2f，回归模式)", g_lastHurst, InpHurstMr)
                            : StringFormat("市场状态: 中性观望 (Hurst=%.3f，等待突破 %.2f)", g_lastHurst, InpHurstTrend));
   color regClr = isTrend ? clrMediumSeaGreen : (isMr ? clrGold : clrLightSteelBlue);
   UpsertHudLabel(pfx + "R1", 26, 56, regimeStr, regClr, 9, true);

   if(posSign != 0)
   {
      double pnl = GetFloatingPnl();
      double stopDist = g_wilderAtr * InpStopMult;
      double stopPx   = (posSign > 0) ? (g_peakFav - stopDist) : (g_peakFav + stopDist);
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("持仓: %s %.2f手 @ %.2f  |  浮盈: %+.2f USD",
                                  posSign > 0 ? "多单" : "空单", InpLots, entryPx, pnl),
                     pnl >= 0 ? clrMediumSeaGreen : clrTomato, 9, true);
      UpsertHudLabel(pfx + "R4", 26, 122,
                     StringFormat("吊灯保护: %.2f (极值 %.2f | 距现价 %.2f)",
                                  stopPx, g_peakFav, MathAbs(bid - stopPx)),
                     clrOrange, 9);
   }
   else
   {
      UpsertHudLabel(pfx + "R2", 26, 78,
                     StringFormat("持仓: 空仓待机  |  现价: %.2f (触发阈值 |Z| >= %.2f)", bid, InpZTrend),
                     clrGainsboro, 9);
      UpsertHudLabel(pfx + "R4", 26, 122,
                     StringFormat("Kalman 水平: %.2f  |  速度 V: %+.2f  |  吊灯: %.1f ATR",
                                  g_kfX, g_kfV, InpStopMult),
                     clrDeepSkyBlue, 9);
   }

   UpsertHudLabel(pfx + "R3", 26, 100,
                  StringFormat("状态因子: Hurst=%.3f  |  Z-Score=%+.2f  |  ATR(%d)=%.2f",
                               g_lastHurst, g_lastZ, InpAtrPeriod, g_wilderAtr),
                  clrLightSteelBlue, 9);
   UpsertHudLabel(pfx + "R5", 26, 144,
                  StringFormat("点差: %d/%d  |  K线倒计时: %s  |  手数: %.2f",
                               spread, InpMaxSpreadPoints, cd, InpLots),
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

   if(g_pendingExit)
   {
      if(!CloseAllEaPositions("retry pending exit")) return;
      g_pendingExit = false; g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0.0;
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

   int minWarmup = MathMax(InpHurstPeriod + 2, InpAtrPeriod + 3);
   if(iBars(_Symbol, InpTimeframe) < minWarmup) return;

   double closePx = iClose(_Symbol, InpTimeframe, 1);
   if(closePx <= 0 || !UpdateIndicators(barTime)) return;
   double atrVal = g_wilderAtr;
   if(atrVal <= 1e-12) { g_lastBarTime = barTime; return; }

   double entryPx; datetime eo; ulong pid;
   int posSign = GetEaPosition(entryPx, eo, pid);
   if(posSign != g_lastPosSign || (pid != 0 && pid != g_posIdent))
   {
      g_lastPosSign    = posSign;
      g_posIdent       = pid;
      g_entryExactTime = eo;
      g_entryBarTime   = BarOpenOf(eo);
      g_peakFav        = (posSign != 0) ? entryPx : 0.0;
   }

   bool isPreFill = (g_entryBarTime > 0 && barTime < g_entryBarTime);

   // 1. Update close-based peak favorable price (matching BaseGoldStrategy._apply_risk_rules)
   if(posSign != 0 && !isPreFill)
   {
      if(g_entryBarTime == 0 || barTime > g_entryBarTime || (g_entryExactTime - g_entryBarTime <= 2))
         g_peakFav = (posSign > 0) ? MathMax(g_peakFav, closePx) : MathMin(g_peakFav, closePx);

      double stopDist = atrVal * InpStopMult;
      double retreat  = (double)posSign * (g_peakFav - closePx);
      if(retreat > 0 && retreat >= stopDist)
      {
         if(!CloseAllEaPositions("chandelier_stop")) g_pendingExit = true;
         else
         {
            if(posSign > 0) g_exitLongTime = barTime; else g_exitShortTime = barTime;
            g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0.0;
         }
         g_lastBarTime = barTime;
         SaveState();
         RenderStatusComment(g_lastPosSign, 0.0);
         return;
      }

      // Choppy mean-reversion take profit at Kalman level (z crosses 0)
      if(InpZMr > 0 && g_lastHurst < InpHurstTrend && g_lastHurst <= InpHurstMr)
      {
         if((posSign > 0 && g_lastZ >= 0) || (posSign < 0 && g_lastZ <= 0))
         {
            if(!CloseAllEaPositions("kalman_mr_tp")) g_pendingExit = true;
            else { g_lastPosSign = 0; g_posIdent = 0; g_peakFav = 0.0; }
            g_lastBarTime = barTime;
            SaveState();
            RenderStatusComment(g_lastPosSign, 0.0);
            return;
         }
      }

      double stopPx = (posSign > 0) ? (g_peakFav - stopDist) : (g_peakFav + stopDist);
      SyncHardStop(posSign, stopPx);
   }

   g_lastBarTime = barTime;
   if(isPreFill) { SaveState(); RenderStatusComment(posSign, entryPx); return; }

   // 2. Evaluate Kalman + Hurst signal
   int direction = 0;
   if(g_lastHurst >= InpHurstTrend)
   {
      if(g_lastZ > InpZTrend && g_kfV > 0) direction = 1;
      else if(g_lastZ < -InpZTrend && g_kfV < 0) direction = -1;
   }
   else if(InpZMr > 0 && g_lastHurst <= InpHurstMr)
   {
      if(g_lastZ < -InpZMr) direction = 1;
      else if(g_lastZ > InpZMr) direction = -1;
   }

   if(direction != 0 && direction * posSign <= 0)
   {
      bool blocked = false;
      datetime exitTs = (direction > 0) ? g_exitLongTime : g_exitShortTime;
      if(InpReentryBars > 0 && exitTs > 0)
      {
         int exitShift = iBarShift(_Symbol, InpTimeframe, exitTs, false);
         int barsSinceExit = (exitShift >= 1) ? (exitShift - 1) : 9999;
         if(barsSinceExit <= InpReentryBars)
         {
            double buf[];
            if(direction > 0)
            {
               if(CopyHigh(_Symbol, InpTimeframe, 2, InpReentryBars, buf) != InpReentryBars ||
                  closePx <= buf[ArrayMaximum(buf)])
                  blocked = true;
            }
            else
            {
               if(CopyLow(_Symbol, InpTimeframe, 2, InpReentryBars, buf) != InpReentryBars ||
                  closePx >= buf[ArrayMinimum(buf)])
                  blocked = true;
            }
         }
      }

      if(!blocked)
      {
         bool okToOpen = true;
         if(posSign != 0)
         {
            okToOpen = CloseAllEaPositions("kalman_reverse");
            if(!okToOpen) g_pendingExit = true;
         }
         if(okToOpen)
         {
            if(OpenDirection(direction, direction > 0 ? "AuLab_KH_Long" : "AuLab_KH_Short"))
               g_peakFav = closePx;
         }
      }
   }

   double curEp; datetime curEo; ulong curPid;
   int finalSign = GetEaPosition(curEp, curEo, curPid);
   RenderStatusComment(finalSign, curEp);
   SaveState();
}
//+------------------------------------------------------------------+
