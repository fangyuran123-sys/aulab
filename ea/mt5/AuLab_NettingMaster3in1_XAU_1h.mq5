//+------------------------------------------------------------------+
//|                            AuLab_NettingMaster3in1_XAU_1h.mq5    |
//|  AuLab Netting 3-in-1 Master Portfolio EA + Macro Red Guard      |
//|  Leg 1: Livshin BOP(10) x VR(4) (Fixed 0.04 #1 · R/M 7.09x)      |
//|  Leg 2: ATR Contango x TR Drift Chandelier (6/7 Yrs · MDD $904)  |
//|  Leg 3: London-NY Core Session Breakout (UTC 07-16 · 2026 Strong)|
//|  Netting Delta Sync + Built-in NFP/Monday & AuLab HTTP Red Guard |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "1.00"
#property description "AuLab 净持仓三合一主控EA (BOP×VR4 + 波动率升水TR + 欧美时段突破 · 净额抵消单图执行 · 内置非农/周一/AuLab宏观红灯禁开仓 + 暗色HUD)"

#include <Trade/Trade.mqh>

//--- 净持仓组合手数设置
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 策略周期 (默认 H1)
input double          InpLotsPerLeg            = 0.04;         // 单腿固定手数 (适配券商最小 0.04 手)
input double          InpMaxNetLots            = 0.08;         // 合成净持仓上限 (0.04=单手共识 / 0.08=双腿上限 / 0.12=全三腿)
input bool            InpEnableLeg1_BopVr4     = true;         // 启用腿1: Livshin BOP × VR(4)
input bool            InpEnableLeg2_ContangoTr = true;         // 启用腿2: ATR 升水 × TR 漂移吊灯
input bool            InpEnableLeg3_LondonNy   = true;         // 启用腿3: 欧美核心时段突破 (UTC 07-16)

//--- 宏观核弹红灯守卫 (仅拦截新开仓，不拦截已有仓位止损)
input bool            InpBlockNfpWindow        = true;         // 每月首周五非农前后红灯禁开新仓 (美东 07:30-09:00)
input bool            InpBlockMondayOpen       = true;         // 周一开盘首小时薄流动性禁开新仓
input string          InpAuLabMacroUrl         = "";           // 可选: 本机 AuLab 接口 http://127.0.0.1:8000/api/macro-calendar (需在MT5允许WebRequest)
input int             InpBrokerUtcOffsetHours  = 2;            // 券商服务器相对 UTC 小时偏移 (主流冬令时+2 / 夏令时+3 / 纯UTC填0)

//--- 实盘执行与可视化
input ulong           InpMagicNumber           = 0;            // Magic号 (净持仓账户默认 0 统一管理全仓; 锁仓账户可设 202652)
input int             InpMaxSpreadPoints       = 80;           // 开仓最大允许点差 (Points, 0=不限; 平仓/减仓不受点差限制)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示左上角暗色中文总控 HUD 面板
input bool            InpShowChartLines        = true;         // 图表绘制综合止损参考线

//--- Global trade & timing state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
bool                    g_indReady       = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastHudTs      = 0;
datetime                g_lastHttpPoll   = 0;
bool                    g_httpMacroRed   = false;
string                  g_macroStatusTxt = "绿灯常规";

//--- Shared market indicators (on latest closed H1 bar)
double                  g_atr14          = 0.0;
double                  g_atr5           = 0.0;
double                  g_atr20          = 0.0;
double                  g_sma48          = 0.0;
double                  g_ema120Now      = 0.0;
double                  g_ema120Prev6    = 0.0;
double                  g_hh12           = 0.0;
double                  g_ll12           = 0.0;
double                  g_bop10          = 0.0;
double                  g_vr4            = 0.0;
double                  g_trDrift10      = 0.0;
double                  g_contangoRatio  = 1.0;

//--- Virtual state for 3 independent legs (0=BOP, 1=Contango, 2=LondonNY)
int                     g_vPos[3]        = {0, 0, 0};
double                  g_vEntry[3]      = {0.0, 0.0, 0.0};
double                  g_vPeak[3]       = {0.0, 0.0, 0.0};
bool                    g_vPeakReady[3]  = {false, false, false};
double                  g_vStop[3]       = {0.0, 0.0, 0.0};
int                     g_vLastDay[3]    = {0, 0, 0};
int                     g_legSignal[3]   = {0, 0, 0};

//+------------------------------------------------------------------+
//| State persistence & naming                                       |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_NetMaster3_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

string HudPrefix()
{
   return StringFormat("AuLabNetM3_%I64u_", InpMagicNumber);
}

void SaveVirtualState()
{
   if(!g_initialized) return;
   for(int i = 0; i < 3; i++)
   {
      string p = StringFormat("L%d_", i);
      GlobalVariableSet(GvKey(p + "Pos"),     (double)g_vPos[i]);
      GlobalVariableSet(GvKey(p + "Entry"),   g_vEntry[i]);
      GlobalVariableSet(GvKey(p + "Peak"),    g_vPeak[i]);
      GlobalVariableSet(GvKey(p + "PkRdy"),   g_vPeakReady[i] ? 1.0 : 0.0);
      GlobalVariableSet(GvKey(p + "Stop"),    g_vStop[i]);
      GlobalVariableSet(GvKey(p + "Day"),     (double)g_vLastDay[i]);
   }
}

void LoadVirtualState()
{
   for(int i = 0; i < 3; i++)
   {
      string p = StringFormat("L%d_", i);
      if(GlobalVariableCheck(GvKey(p + "Pos")))   g_vPos[i]       = (int)GlobalVariableGet(GvKey(p + "Pos"));
      if(GlobalVariableCheck(GvKey(p + "Entry"))) g_vEntry[i]     = GlobalVariableGet(GvKey(p + "Entry"));
      if(GlobalVariableCheck(GvKey(p + "Peak")))  g_vPeak[i]      = GlobalVariableGet(GvKey(p + "Peak"));
      if(GlobalVariableCheck(GvKey(p + "PkRdy"))) g_vPeakReady[i] = (GlobalVariableGet(GvKey(p + "PkRdy")) > 0.5);
      if(GlobalVariableCheck(GvKey(p + "Stop")))  g_vStop[i]      = GlobalVariableGet(GvKey(p + "Stop"));
      if(GlobalVariableCheck(GvKey(p + "Day")))   g_vLastDay[i]   = (int)GlobalVariableGet(GvKey(p + "Day"));
   }
}

//+------------------------------------------------------------------+
//| DST-aware UTC / NY time & Macro Red Guard                        |
//+------------------------------------------------------------------+
bool IsUsDstUtc(const datetime utcTs)
{
   MqlDateTime dt;
   TimeToStruct(utcTs, dt);
   if(dt.mon < 3 || dt.mon > 11) return false;
   if(dt.mon > 3 && dt.mon < 11) return true;
   // March: 2nd Sunday; November: 1st Sunday
   int firstDow = (dt.day_of_week - ((dt.day - 1) % 7) + 7) % 7;
   int firstSun = 1 + ((7 - firstDow) % 7);
   if(dt.mon == 3)
   {
      int secondSun = firstSun + 7;
      if(dt.day > secondSun) return true;
      if(dt.day < secondSun) return false;
      return (dt.hour >= 7);
   }
   if(dt.day < firstSun) return true;
   if(dt.day > firstSun) return false;
   return (dt.hour < 6);
}

int XauTradingDayKey(const datetime serverBarTime)
{
   datetime utcTs = serverBarTime - (datetime)(InpBrokerUtcOffsetHours * 3600);
   int nyShift = IsUsDstUtc(utcTs) ? -4 : -5;
   datetime nyTs = utcTs + (datetime)(nyShift * 3600);
   // Trading day rolls at 17:00 America/New_York
   datetime shifted = nyTs + 7 * 3600;
   MqlDateTime dt;
   TimeToStruct(shifted, dt);
   return dt.year * 10000 + dt.mon * 100 + dt.day;
}

void PollAuLabMacroHttpIfEnabled()
{
   if(MQLInfoInteger(MQL_TESTER)) return;
   if(StringLen(InpAuLabMacroUrl) < 10) { g_httpMacroRed = false; return; }
   datetime nowTs = TimeCurrent();
   if(g_lastHttpPoll > 0 && (nowTs - g_lastHttpPoll) < 300) return;
   g_lastHttpPoll = nowTs;

   char postData[];
   char result[];
   string headers = "";
   int code = WebRequest("GET", InpAuLabMacroUrl, "", NULL, 2500, postData, 0, result, headers);
   if(code == 200 && ArraySize(result) > 0)
   {
      string body = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
      g_httpMacroRed = (StringFind(body, "\"guard_level\":\"RED\"") >= 0 ||
                        StringFind(body, "\"guard_level\": \"RED\"") >= 0);
   }
}

bool IsMacroEntryBlocked(const datetime serverBarTime, string &reasonOut)
{
   reasonOut = "绿灯常规";
   datetime utcTs = serverBarTime - (datetime)(InpBrokerUtcOffsetHours * 3600);
   int nyShift = IsUsDstUtc(utcTs) ? -4 : -5;
   datetime nyTs = utcTs + (datetime)(nyShift * 3600);
   MqlDateTime ny;
   TimeToStruct(nyTs, ny);

   // 1. Monday reopen thin-liquidity first hour (Sun 18:00-19:00 NY)
   if(InpBlockMondayOpen && ny.day_of_week == 0 && ny.hour == 18)
   {
      reasonOut = "红灯·周一开盘首小时";
      return true;
   }

   // 2. First Friday NFP red window (NY 07:30-09:00)
   if(InpBlockNfpWindow && ny.day_of_week == 5 && ny.day >= 1 && ny.day <= 7)
   {
      int nyMin = ny.hour * 60 + ny.min;
      if(nyMin >= 450 && nyMin <= 540)
      {
         reasonOut = "红灯·非农NFP核弹窗";
         return true;
      }
   }

   // 3. Optional live AuLab /api/macro-calendar RED guard (covers FOMC, CPI, PCE, NFP)
   PollAuLabMacroHttpIfEnabled();
   if(g_httpMacroRed)
   {
      reasonOut = "红灯·AuLab宏观禁开";
      return true;
   }
   return false;
}

//+------------------------------------------------------------------+
//| Broker helpers & exact indicator engine                          |
//+------------------------------------------------------------------+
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

double NormalizeLots(const double rawLots)
{
   double minLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double maxLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double step   = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(minLot <= 0 || maxLot <= 0 || step <= 0 || rawLots < minLot - 1e-9) return 0.0;
   double clamped = MathMin(maxLot, rawLots);
   double steps   = MathRound((clamped - minLot) / step);
   return NormalizeDouble(MathMax(minLot, MathMin(maxLot, minLot + steps * step)), 2);
}

double WilderAtrFromArrays(const double &h[], const double &l[], const double &c[], const int n, const int period)
{
   if(n <= period + 1) return 0.0;
   double sum = 0.0;
   for(int i = 1; i <= period; i++)
      sum += MathMax(h[i] - l[i], MathMax(MathAbs(h[i] - c[i - 1]), MathAbs(l[i] - c[i - 1])));
   double atr = sum / (double)period;
   for(int i = period + 1; i < n; i++)
   {
      double tr = MathMax(h[i] - l[i], MathMax(MathAbs(h[i] - c[i - 1]), MathAbs(l[i] - c[i - 1])));
      atr = ((double)(period - 1) * atr + tr) / (double)period;
   }
   return atr;
}

double VarianceRatio4(const double &c[], const int n)
{
   if(n < 49) return 0.0;
   int start = n - 49;
   double one[48];
   double sum1 = 0.0;
   for(int i = 0; i < 48; i++)
   {
      double p0 = c[start + i], p1 = c[start + i + 1];
      if(p0 <= 0.0 || p1 <= 0.0) return 0.0;
      one[i] = MathLog(p1 / p0);
      sum1 += one[i];
   }
   double mean1 = sum1 / 48.0;
   double v1Sum = 0.0;
   for(int i = 0; i < 48; i++)
   {
      double d = one[i] - mean1;
      v1Sum += d * d;
   }
   double var1 = v1Sum / 47.0; // sample variance
   if(var1 <= 1e-18) return 0.0;

   double drift = 4.0 * mean1;
   double denom = 4.0 * 45.0 * (1.0 - 4.0 / 48.0);
   double v4Sum = 0.0;
   for(int i = 0; i < 45; i++)
   {
      double r4 = MathLog(c[start + i + 4] / c[start + i]) - drift;
      v4Sum += r4 * r4;
   }
   return (v4Sum / denom) / var1;
}

bool ComputeAllIndicators()
{
   int need = 600;
   int avail = iBars(_Symbol, InpTimeframe);
   int count = MathMin(avail - 1, need);
   if(count < 160) return false;

   double o[], h[], l[], c[];
   datetime t[];
   ArraySetAsSeries(o, false); ArraySetAsSeries(h, false);
   ArraySetAsSeries(l, false); ArraySetAsSeries(c, false);
   ArraySetAsSeries(t, false);

   if(CopyOpen(_Symbol, InpTimeframe, 1, count, o) != count ||
      CopyHigh(_Symbol, InpTimeframe, 1, count, h) != count ||
      CopyLow(_Symbol, InpTimeframe, 1, count, l) != count ||
      CopyClose(_Symbol, InpTimeframe, 1, count, c) != count ||
      CopyTime(_Symbol, InpTimeframe, 1, count, t) != count)
      return false;

   int last = count - 1;
   g_atr14 = WilderAtrFromArrays(h, l, c, count, 14);
   g_atr5  = WilderAtrFromArrays(h, l, c, count, 5);
   g_atr20 = WilderAtrFromArrays(h, l, c, count, 20);
   if(g_atr14 <= 1e-12 || g_atr20 <= 1e-12) return false;
   g_contangoRatio = g_atr5 / g_atr20;

   // SMA(48)
   double s48 = 0.0;
   for(int i = count - 48; i < count; i++) s48 += c[i];
   g_sma48 = s48 / 48.0;

   // EMA(120) now & 6 bars ago
   double alpha = 2.0 / 121.0;
   double emaSum = 0.0;
   for(int i = 0; i < 120; i++) emaSum += c[i];
   double ema = emaSum / 120.0;
   double emaPrev6 = ema;
   for(int i = 120; i < count; i++)
   {
      ema = alpha * c[i] + (1.0 - alpha) * ema;
      if(i == last - 6) emaPrev6 = ema;
   }
   g_ema120Now   = ema;
   g_ema120Prev6 = emaPrev6;

   // 12-bar prior HH/LL (for London-NY)
   double hh = -1e18, ll = 1e18;
   for(int i = last - 12; i < last; i++)
   {
      if(h[i] > hh) hh = h[i];
      if(l[i] < ll) ll = l[i];
   }
   g_hh12 = hh;
   g_ll12 = ll;

   // Leg 1: BOP(10) + VR(4)
   double bopSum = 0.0;
   for(int i = count - 10; i < count; i++)
   {
      double sp = h[i] - l[i];
      if(sp > 1e-12) bopSum += (c[i] - o[i]) / sp;
   }
   g_bop10 = bopSum / 10.0;
   g_vr4   = VarianceRatio4(c, count);

   double cl = c[last], hi1 = h[last - 1], lo1 = l[last - 1], cl10 = c[last - 10];
   g_legSignal[0] = 0;
   if(g_bop10 > 0.30 && cl > MathMax(cl10, hi1) && g_vr4 > 1.10)      g_legSignal[0] = 1;
   else if(g_bop10 < -0.30 && cl < MathMin(cl10, lo1) && g_vr4 > 1.10) g_legSignal[0] = -1;

   // Leg 2: ATR(5)/ATR(20) < 0.85 + |TR Drift(10)| >= 0.35 + SMA(48) + prior bar break
   double trSum10 = 0.0, bodySum10 = 0.0;
   for(int i = count - 10; i < count; i++)
   {
      trSum10   += MathMax(h[i] - l[i], MathMax(MathAbs(h[i] - c[i - 1]), MathAbs(l[i] - c[i - 1])));
      bodySum10 += (c[i] - o[i]);
   }
   g_trDrift10 = (trSum10 > 1e-12) ? (bodySum10 / trSum10) : 0.0;
   g_legSignal[1] = 0;
   if(g_contangoRatio < 0.85)
   {
      if(cl > hi1 && cl > g_sma48 && g_trDrift10 >= 0.35)       g_legSignal[1] = 1;
      else if(cl < lo1 && cl < g_sma48 && g_trDrift10 <= -0.35) g_legSignal[1] = -1;
   }

   // Leg 3: London-NY Core Session (UTC 07-16) + EMA(120) slope + 12-bar breakout
   datetime utcBar = t[last] - (datetime)(InpBrokerUtcOffsetHours * 3600);
   MqlDateTime udt;
   TimeToStruct(utcBar, udt);
   bool inSession = (udt.hour >= 7 && udt.hour <= 16);
   g_legSignal[2] = 0;
   if(inSession)
   {
      if(g_ema120Now > g_ema120Prev6 && cl > g_ema120Now && cl > g_hh12)      g_legSignal[2] = 1;
      else if(g_ema120Now < g_ema120Prev6 && cl < g_ema120Now && cl < g_ll12) g_legSignal[2] = -1;
   }

   g_indReady = true;
   return true;
}

//+------------------------------------------------------------------+
//| Netting actual position read & delta execution                   |
//+------------------------------------------------------------------+
bool MatchesAccountPosition()
{
   if(PositionGetString(POSITION_SYMBOL) != _Symbol) return false;
   if(InpMagicNumber > 0 && (ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) return false;
   return true;
}

double GetActualNetLots(double &avgPxOut, double &floatPnlOut)
{
   double signedVol = 0.0, wPx = 0.0, absVol = 0.0;
   floatPnlOut = 0.0;
   avgPxOut = 0.0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || !PositionSelectByTicket(tk)) continue;
      if(!MatchesAccountPosition()) continue;
      double vol = PositionGetDouble(POSITION_VOLUME);
      double px  = PositionGetDouble(POSITION_PRICE_OPEN);
      ENUM_POSITION_TYPE pt = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
      signedVol   += (pt == POSITION_TYPE_BUY) ? vol : -vol;
      wPx         += px * vol;
      absVol      += vol;
      floatPnlOut += PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
   }
   if(absVol > 1e-9) avgPxOut = wPx / absVol;
   return NormalizeDouble(signedVol, 2);
}

double ComputeTargetNetLots()
{
   int votes = 0;
   if(InpEnableLeg1_BopVr4)     votes += g_vPos[0];
   if(InpEnableLeg2_ContangoTr) votes += g_vPos[1];
   if(InpEnableLeg3_LondonNy)   votes += g_vPos[2];
   double raw = (double)votes * InpLotsPerLeg;
   double cap = MathMax(InpLotsPerLeg, InpMaxNetLots);
   if(raw > cap)  raw = cap;
   if(raw < -cap) raw = -cap;
   if(MathAbs(raw) < 1e-6) return 0.0;
   double norm = NormalizeLots(MathAbs(raw));
   return (raw > 0.0) ? norm : -norm;
}

bool CloseAllManagedPositions(const string reason)
{
   bool allOk = true;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || !PositionSelectByTicket(tk)) continue;
      if(!MatchesAccountPosition()) continue;
      if(!g_trade.PositionClose(tk))
      {
         allOk = false;
         PrintFormat("[AuLab NetMaster3] Close failed #%I64u (%s): %u", tk, reason, g_trade.ResultRetcode());
      }
   }
   return allOk;
}

void SyncNettingPosition()
{
   double target = ComputeTargetNetLots();
   double avgPx = 0.0, pnl = 0.0;
   double actual = GetActualNetLots(avgPx, pnl);
   double minLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   if(minLot <= 0.0) minLot = 0.01;

   double delta = NormalizeDouble(target - actual, 2);
   if(MathAbs(delta) < minLot - 1e-6) return;

   // Risk reduction / full flat never blocked by spread
   if(MathAbs(target) < 1e-6)
   {
      CloseAllManagedPositions("NetMaster3_flat");
      return;
   }

   // Direction flip: close existing first, then open target
   if(actual * target < -1e-9)
   {
      if(!CloseAllManagedPositions("NetMaster3_flip")) return;
      actual = 0.0;
      delta  = target;
   }

   bool isIncreasing = (MathAbs(target) > MathAbs(actual) + 1e-6);
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   if(isIncreasing && InpMaxSpreadPoints > 0 && spread > InpMaxSpreadPoints)
   {
      PrintFormat("[AuLab NetMaster3] Spread %d > %d, deferring net increase to %.2f", spread, InpMaxSpreadPoints, target);
      return;
   }

   double orderLots = NormalizeLots(MathAbs(delta));
   if(orderLots <= 0.0) return;

   bool ok = (delta > 0.0)
             ? g_trade.Buy(orderLots, _Symbol, 0.0, 0.0, 0.0, "AuLab_NetMaster3")
             : g_trade.Sell(orderLots, _Symbol, 0.0, 0.0, 0.0, "AuLab_NetMaster3");
   if(!ok)
      PrintFormat("[AuLab NetMaster3] Rebalance %.2f -> %.2f failed: %u (%s)",
                  actual, target, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
   else
      PrintFormat("[AuLab NetMaster3] Rebalanced net %.2f -> %.2f (delta %+.2f)", actual, target, delta);
}

//+------------------------------------------------------------------+
//| Dark HUD & Chart Visuals                                         |
//+------------------------------------------------------------------+
string FormatCountdown(const datetime barOpen)
{
   int secPer = PeriodSeconds(InpTimeframe);
   if(secPer <= 0 || barOpen <= 0) return "--:--";
   int rem = (int)((barOpen + secPer) - TimeCurrent());
   if(rem < 0) rem = 0;
   return StringFormat("%02d:%02d", rem / 60, rem % 60);
}

void UpsertHudBg(const string name, const int x, const int y, const int w, const int h)
{
   if(ObjectFind(0, name) < 0)
   {
      ObjectCreate(0, name, OBJ_RECTANGLE_LABEL, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_BGCOLOR, C'18,22,29');
      ObjectSetInteger(0, name, OBJPROP_BORDER_COLOR, C'54,66,84');
      ObjectSetInteger(0, name, OBJPROP_BORDER_TYPE, BORDER_FLAT);
      ObjectSetInteger(0, name, OBJPROP_BACK, false);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   }
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_XSIZE, w);
   ObjectSetInteger(0, name, OBJPROP_YSIZE, h);
}

void UpsertHudLabel(const string name, const int x, const int y, const string text, const color clr, const int sz = 9, const bool bold = false)
{
   if(ObjectFind(0, name) < 0)
   {
      ObjectCreate(0, name, OBJ_LABEL, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetString(0, name, OBJPROP_FONT, bold ? "Microsoft YaHei Bold" : "Microsoft YaHei");
      ObjectSetInteger(0, name, OBJPROP_BACK, false);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   }
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, sz);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetString(0, name, OBJPROP_TEXT, text);
}

string LegStateText(const int idx, const string name, const bool enabled)
{
   if(!enabled) return StringFormat("%s: 已关闭", name);
   if(g_vPos[idx] == 0) return StringFormat("%s: 空仓待机", name);
   return StringFormat("%s: %s @ %.1f | 止损 %.1f",
                       name, g_vPos[idx] > 0 ? "做多" : "做空", g_vEntry[idx], g_vStop[idx]);
}

void RenderDashboard()
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;
   string pfx = HudPrefix();
   double avgPx = 0.0, floatPnl = 0.0;
   double actualNet = GetActualNetLots(avgPx, floatPnl);
   double targetNet = ComputeTargetNetLots();
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx + "Hud_");
      Comment(StringFormat("AuLab Netting 3-in-1 | 目标:%+.2f 实际:%+.2f | 浮盈:%+.1f | %s | 倒计时:%s",
                           targetNet, actualNet, floatPnl, g_macroStatusTxt, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Hud_Bg", 14, 24, 575, 224);
   UpsertHudLabel(pfx + "Hud_T", 26, 32,
                  StringFormat("AuLab 净持仓 3合1 主控EA  |  %s · %s  |  单腿%.2f 上限%.2f手",
                               _Symbol, EnumToString(InpTimeframe), InpLotsPerLeg, InpMaxNetLots),
                  clrGold, 9, true);

   color netClr = (actualNet > 0.0) ? clrLimeGreen : ((actualNet < 0.0) ? clrTomato : clrSilver);
   UpsertHudLabel(pfx + "Hud_Net", 26, 58,
                  StringFormat("净持仓: 实际 %+.2f手 / 目标 %+.2f手  |  浮盈: %+.2f USD",
                               actualNet, targetNet, floatPnl),
                  netClr, 9, true);

   UpsertHudLabel(pfx + "Hud_L1", 26, 84,
                  LegStateText(0, "腿1 BOP×VR4  ", InpEnableLeg1_BopVr4),
                  g_vPos[0] > 0 ? clrMediumSeaGreen : (g_vPos[0] < 0 ? clrTomato : clrLightSteelBlue), 9);
   UpsertHudLabel(pfx + "Hud_L2", 26, 106,
                  LegStateText(1, "腿2 升水×TR  ", InpEnableLeg2_ContangoTr),
                  g_vPos[1] > 0 ? clrMediumSeaGreen : (g_vPos[1] < 0 ? clrTomato : clrLightSteelBlue), 9);
   UpsertHudLabel(pfx + "Hud_L3", 26, 128,
                  LegStateText(2, "腿3 欧美时段 ", InpEnableLeg3_LondonNy),
                  g_vPos[2] > 0 ? clrMediumSeaGreen : (g_vPos[2] < 0 ? clrTomato : clrLightSteelBlue), 9);

   UpsertHudLabel(pfx + "Hud_Ind", 26, 154,
                  StringFormat("BOP:%.2f VR4:%.2f | 升水比:%.2f TR漂移:%.2f | ATR14:%.1f",
                               g_bop10, g_vr4, g_contangoRatio, g_trDrift10, g_atr14),
                  clrDeepSkyBlue, 9);

   bool isRed = (StringFind(g_macroStatusTxt, "红灯") >= 0);
   UpsertHudLabel(pfx + "Hud_Mac", 26, 178,
                  StringFormat("宏观守卫: %s  |  点差: %d/%d  |  K线倒计时: %s",
                               g_macroStatusTxt, spread, InpMaxSpreadPoints, cd),
                  isRed ? clrOrangeRed : clrMediumSeaGreen, 9, isRed);

   UpsertHudLabel(pfx + "Hud_Foot", 26, 202,
                  StringFormat("Magic: %I64u (%s)  |  净额自动抵消防互杀",
                               InpMagicNumber, InpMagicNumber == 0 ? "Netting全仓" : "隔离模式"),
                  clrDarkGray, 8);
   ChartRedraw(0);
}

//+------------------------------------------------------------------+
//| Lifecycle & Bar Close Engine                                     |
//+------------------------------------------------------------------+
int OnInit()
{
   g_initialized = false;
   if(InpLotsPerLeg <= 0.0 || InpMaxNetLots < InpLotsPerLeg)
   {
      Alert("[AuLab NetMaster3] InpMaxNetLots 必须 >= InpLotsPerLeg！");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(InpMagicNumber > 0) g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   LoadVirtualState();
   g_lastBarTime = iTime(_Symbol, InpTimeframe, 1);
   if(g_lastBarTime > 0)
   {
      ComputeAllIndicators();
      IsMacroEntryBlocked(TimeCurrent(), g_macroStatusTxt);
   }

   g_initialized = true;
   SaveVirtualState();
   RenderDashboard();
   PrintFormat("[AuLab NetMaster3 v1.0] Ready %s %s | LegLots=%.2f MaxNet=%.2f Magic=%I64u",
               _Symbol, EnumToString(InpTimeframe), InpLotsPerLeg, InpMaxNetLots, InpMagicNumber);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   if(g_initialized && reason != REASON_INITFAILED) SaveVirtualState();
   ObjectsDeleteAll(0, HudPrefix());
   Comment("");
}

void OnTick()
{
   if(!g_initialized) return;

   datetime barTime = iTime(_Symbol, InpTimeframe, 1);
   if(barTime <= 0 || barTime == g_lastBarTime)
   {
      datetime nowTs = TimeCurrent();
      if(nowTs != g_lastHudTs)
      {
         g_lastHudTs = nowTs;
         IsMacroEntryBlocked(nowTs, g_macroStatusTxt);
         RenderDashboard();
      }
      return;
   }

   if(!ComputeAllIndicators()) return;
   g_lastBarTime = barTime;

   double closePx = iClose(_Symbol, InpTimeframe, 1);
   double highPx  = iHigh(_Symbol, InpTimeframe, 1);
   double lowPx   = iLow(_Symbol, InpTimeframe, 1);
   if(closePx <= 0.0 || g_atr14 <= 1e-12) return;

   int dayKey = XauTradingDayKey(barTime);
   bool macroBlocked = IsMacroEntryBlocked(TimeCurrent(), g_macroStatusTxt);

   // 1. Evaluate virtual exits on all 3 legs (NEVER blocked by macro guard!)
   // Leg 0 (BOPxVR4) & Leg 1 (Contango): 5.0 ATR close-based Chandelier
   for(int i = 0; i < 2; i++)
   {
      if(g_vPos[i] != 0)
      {
         if(!g_vPeakReady[i]) { g_vPeak[i] = closePx; g_vPeakReady[i] = true; }
         else g_vPeak[i] = (g_vPos[i] > 0) ? MathMax(g_vPeak[i], closePx) : MathMin(g_vPeak[i], closePx);
         double w = 5.0 * g_atr14;
         g_vStop[i] = (g_vPos[i] > 0) ? (g_vPeak[i] - w) : (g_vPeak[i] + w);
         if((double)g_vPos[i] * (g_vPeak[i] - closePx) >= w)
         {
            g_vPos[i] = 0; g_vEntry[i] = 0.0; g_vPeak[i] = 0.0; g_vPeakReady[i] = false; g_vStop[i] = 0.0;
         }
      }
   }

   // Leg 2 (London-NY): 2.5 ATR initial hard stop + 5.5 ATR high/low Chandelier
   if(g_vPos[2] != 0)
   {
      g_vPeak[2] = (g_vPos[2] > 0) ? MathMax(g_vPeak[2], highPx) : MathMin(g_vPeak[2], lowPx);
      double trailSl = (g_vPos[2] > 0) ? (g_vPeak[2] - 5.5 * g_atr14) : (g_vPeak[2] + 5.5 * g_atr14);
      g_vStop[2] = (g_vPos[2] > 0) ? MathMax(g_vStop[2], trailSl) : MathMin(g_vStop[2], trailSl);
      bool stopped = (g_vPos[2] > 0) ? (closePx <= g_vStop[2]) : (closePx >= g_vStop[2]);
      if(stopped)
      {
         g_vPos[2] = 0; g_vEntry[2] = 0.0; g_vPeak[2] = 0.0; g_vPeakReady[2] = false; g_vStop[2] = 0.0;
      }
   }

   // 2. Evaluate virtual new entries (blocked if macro guard is RED)
   bool enabledArr[3];
   enabledArr[0] = InpEnableLeg1_BopVr4;
   enabledArr[1] = InpEnableLeg2_ContangoTr;
   enabledArr[2] = InpEnableLeg3_LondonNy;
   if(!macroBlocked)
   {
      for(int i = 0; i < 3; i++)
      {
         if(!enabledArr[i]) { g_vPos[i] = 0; continue; }
         int sig = g_legSignal[i];
         if(sig == 0 || sig * g_vPos[i] > 0) continue;
         if(i < 2 && g_vLastDay[i] == dayKey) continue; // Leg 0 & Leg 1: max 1 entry per XAU trading day

         g_vPos[i]       = sig;
         g_vEntry[i]     = closePx;
         g_vPeak[i]      = closePx;
         g_vPeakReady[i] = false;
         g_vStop[i]      = (i == 2)
                           ? (closePx - (double)sig * 2.5 * g_atr14)
                           : (closePx - (double)sig * 5.0 * g_atr14);
         g_vLastDay[i]   = dayKey;
      }
   }

   // 3. Reconcile synthesized net lots with actual MT5 Netting position
   SyncNettingPosition();
   SaveVirtualState();
   RenderDashboard();
}
//+------------------------------------------------------------------+
