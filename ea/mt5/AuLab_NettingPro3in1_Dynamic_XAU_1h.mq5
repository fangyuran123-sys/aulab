//+------------------------------------------------------------------+
//|                         AuLab_NettingPro3in1_Dynamic_XAU_1h.mq5  |
//|  AuLab 机构孵化版 · 3合1动态仓位 Netting 主控EA (Trio-B 7/7全正)  |
//|  Leg 1: 首2小时 IB × CLV 线性信念 + 1h SuperTrend(14, 4.5)       |
//|  Leg 2: 8H 波动率升水 × Qstick(6) + 8H SuperTrend(10, 2.5) (+0h) |
//|  Leg 3: 1h ATR 升水 × TR 漂移 + 5.0 ATR 收盘吊灯                 |
//|  动态 IAR 0.04步长 + 净额抵消 + 宏观红灯/保本 + 服务端灾害硬止损   |
//+------------------------------------------------------------------+
#property copyright "AuLab Quantitative Platform"
#property version   "2.00"
#property description "AuLab 机构孵化版 3合1动态Netting EA (首2hIB + 8H升水Qstick + 1h升水TR · 7/7正年份 · 0.04步长动态IAR · 灾害硬止损 + 宏观红灯自动保本)"

#include <Trade/Trade.mqh>

//--- 1. 动态仓位与净持仓风控设置 (默认已针对 $10,000 / 100x / 0.04步长 优化；放大至 $100k+ 无需改代码)
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 宿主图表周期 (固定 H1)
input bool            InpUseDynamicSizing      = true;         // true=动态IAR风险定仓(按0.04步长自动扩缩); false=固定手数
input double          InpRiskScale             = 1.00;         // 动态风险倍率 (1.00=稳健0.25%/腿·MDD18%; 1.40=进取0.35%/腿·Sh1.55)
input double          InpFixedLotsPerLeg       = 0.04;         // 单腿固定手数 (仅关闭动态定仓时生效)
input double          InpMaxLotsPerLeg         = 0.12;         // 单腿最大手数上限 ($10k建议0.12; $100k可调至1.00)
input double          InpMaxNetLots            = 0.16;         // 合成净持仓封顶 ($10k稳健0.16 / 进取0.20; $100k可调至2.00)
input bool            InpEnableLeg1_First2hIb  = true;         // 启用腿1: 首2小时开盘区间 IB × CLV SuperTrend(4.5)
input bool            InpEnableLeg2_Mtf8hCont  = true;         // 启用腿2: 8H 波动率升水 × Qstick SuperTrend(2.5)
input bool            InpEnableLeg3_ContangoTr = true;         // 启用腿3: 1h ATR 升水 × TR 漂移吊灯(5.0)

//--- 2. 服务端灾害硬止损 & 宏观红灯守卫
input double          InpCatastropheSlAtr      = 8.0;          // 服务端灾害硬止损倍数 (ATR14, 0=关闭; 平时由收盘线平仓，防黑天鹅/断网)
input double          InpMaxLossUsd            = 1200.0;       // 服务端单笔灾害绝对兜底上限 (USD, 0=不限; 与ATR硬损取更紧者)
input bool            InpBlockNfpWindow        = true;         // 每月首周五非农前后红灯禁开新仓 (美东 07:30-09:00)
input bool            InpBlockMondayOpen       = true;         // 周一开盘首小时薄流动性禁开新仓 (美东周日 18:00-19:00)
input bool            InpMacroBreakevenOnRed   = true;         // 进入宏观红灯时，若净持仓浮盈 >= 触发阈值则自动推服务端保本止损
input double          InpBreakevenTriggerAtr   = 1.0;          // 红灯自动推保本所需最小浮盈 (ATR14 倍数)
input string          InpAuLabMacroUrl         = "";           // 可选: http://127.0.0.1:8000/api/macro-calendar (覆盖CPI/FOMC/PCE/NFP)
input int             InpBrokerUtcOffsetHours  = 2;            // 券商服务器相对 UTC 偏移 (冬令时+2 / 夏令时+3 / 纯UTC填0)

//--- 3. 实盘执行与可视化
input ulong           InpMagicNumber           = 0;            // Magic号 (净持仓账户默认 0 统一管理全仓; 锁仓账户可设 202653)
input int             InpMaxSpreadPoints       = 80;           // 开仓/加仓最大允许点差 (Points, 0=不限; 平仓/减仓不受限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示左上角暗色中文机构总控 HUD
input bool            InpShowChartLines        = true;         // 图表绘制三腿止损与服务端灾害防线

//--- Global runtime & trade state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
bool                    g_indReady       = false;
datetime                g_lastBarTime    = 0;
datetime                g_lastHudTs      = 0;
datetime                g_lastHttpPoll   = 0;
bool                    g_httpMacroRed   = false;
string                  g_macroStatusTxt = "绿灯常规";
bool                    g_hadRealPos     = false;
int                     g_lastRealSign   = 0;

//--- Latest shared H1 + 8H indicator snapshot
double                  g_atr14          = 0.0;
double                  g_iarRank1h      = 0.5;
double                  g_st1hLine       = 0.0;
int                     g_st1hDir        = 0;
int                     g_st1hFlip       = 0;
double                  g_ibHigh         = 0.0;
double                  g_ibLow          = 0.0;
bool                    g_ibReady        = false;
double                  g_clv6           = 0.0;
double                  g_convScale      = 1.0;

double                  g_atr14_8h       = 0.0;
double                  g_iarRank8h      = 0.5;
double                  g_contango8h     = 1.0;
int                     g_st8hDir        = 0;
int                     g_st8hFlip       = 0;
double                  g_st8hLine       = 0.0;
bool                    g_sealed8hNow    = false;
long                    g_last8hBucketId = 0;

double                  g_contango1h     = 1.0;
double                  g_trDrift10      = 0.0;
double                  g_sma48          = 0.0;

//--- Virtual state for 3 orthogonal legs (0=First2hIB, 1=Mtf8hContango, 2=Contango1hTR)
int                     g_vPos[3]        = {0, 0, 0};
double                  g_vLots[3]       = {0.0, 0.0, 0.0};  // signed dynamic lots per leg
double                  g_vEntry[3]      = {0.0, 0.0, 0.0};
double                  g_vPeak[3]       = {0.0, 0.0, 0.0};
bool                    g_vPeakReady[3]  = {false, false, false};
double                  g_vStop[3]       = {0.0, 0.0, 0.0};
int                     g_vLastDay[3]    = {0, 0, 0};
int                     g_legSignal[3]   = {0, 0, 0};
double                  g_lastServerSl   = 0.0;

//+------------------------------------------------------------------+
//| Persistence & naming                                             |
//+------------------------------------------------------------------+
string GvKey(const string suffix)
{
   string env = MQLInfoInteger(MQL_TESTER) ? "Test" : "Live";
   return StringFormat("AuLab_%s_%I64d_%s_NetPro3_%I64u_%s",
                       env, AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagicNumber, suffix);
}

string HudPrefix()
{
   return StringFormat("AuLabNetPro3_%I64u_", InpMagicNumber);
}

void SaveVirtualState()
{
   if(!g_initialized) return;
   GlobalVariableSet(GvKey("HadReal"),  g_hadRealPos ? 1.0 : 0.0);
   GlobalVariableSet(GvKey("RealSign"), (double)g_lastRealSign);
   GlobalVariableSet(GvKey("Last8hB"),  (double)g_last8hBucketId);
   for(int i = 0; i < 3; i++)
   {
      string p = StringFormat("L%d_", i);
      GlobalVariableSet(GvKey(p + "Pos"),   (double)g_vPos[i]);
      GlobalVariableSet(GvKey(p + "Lots"),  g_vLots[i]);
      GlobalVariableSet(GvKey(p + "Entry"), g_vEntry[i]);
      GlobalVariableSet(GvKey(p + "Peak"),  g_vPeak[i]);
      GlobalVariableSet(GvKey(p + "PkRdy"), g_vPeakReady[i] ? 1.0 : 0.0);
      GlobalVariableSet(GvKey(p + "Stop"),  g_vStop[i]);
      GlobalVariableSet(GvKey(p + "Day"),   (double)g_vLastDay[i]);
   }
}

void LoadVirtualState()
{
   if(GlobalVariableCheck(GvKey("HadReal")))  g_hadRealPos     = (GlobalVariableGet(GvKey("HadReal")) > 0.5);
   if(GlobalVariableCheck(GvKey("RealSign"))) g_lastRealSign   = (int)GlobalVariableGet(GvKey("RealSign"));
   if(GlobalVariableCheck(GvKey("Last8hB")))  g_last8hBucketId = (long)GlobalVariableGet(GvKey("Last8hB"));
   for(int i = 0; i < 3; i++)
   {
      string p = StringFormat("L%d_", i);
      if(GlobalVariableCheck(GvKey(p + "Pos")))   g_vPos[i]       = (int)GlobalVariableGet(GvKey(p + "Pos"));
      if(GlobalVariableCheck(GvKey(p + "Lots")))  g_vLots[i]      = GlobalVariableGet(GvKey(p + "Lots"));
      if(GlobalVariableCheck(GvKey(p + "Entry"))) g_vEntry[i]     = GlobalVariableGet(GvKey(p + "Entry"));
      if(GlobalVariableCheck(GvKey(p + "Peak")))  g_vPeak[i]      = GlobalVariableGet(GvKey(p + "Peak"));
      if(GlobalVariableCheck(GvKey(p + "PkRdy"))) g_vPeakReady[i] = (GlobalVariableGet(GvKey(p + "PkRdy")) > 0.5);
      if(GlobalVariableCheck(GvKey(p + "Stop")))  g_vStop[i]      = GlobalVariableGet(GvKey(p + "Stop"));
      if(GlobalVariableCheck(GvKey(p + "Day")))   g_vLastDay[i]   = (int)GlobalVariableGet(GvKey(p + "Day"));
   }
}

void ClearLeg(const int i)
{
   g_vPos[i]       = 0;
   g_vLots[i]      = 0.0;
   g_vEntry[i]     = 0.0;
   g_vPeak[i]      = 0.0;
   g_vPeakReady[i] = false;
   g_vStop[i]      = 0.0;
}

//+------------------------------------------------------------------+
//| DST-aware NY Trading Day, 8H Bucket Clock & Macro Red Guard      |
//+------------------------------------------------------------------+
bool IsUsDstUtc(const datetime utcTs)
{
   MqlDateTime dt;
   TimeToStruct(utcTs, dt);
   if(dt.mon < 3 || dt.mon > 11) return false;
   if(dt.mon > 3 && dt.mon < 11) return true;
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

datetime ServerToNyTime(const datetime serverTs)
{
   datetime utcTs = serverTs - (datetime)(InpBrokerUtcOffsetHours * 3600);
   int nyShift = IsUsDstUtc(utcTs) ? -4 : -5;
   return utcTs + (datetime)(nyShift * 3600);
}

int XauTradingDayKey(const datetime serverBarTime)
{
   // Trading day rolls at 17:00 America/New_York (+7h maps 17:00 -> 00:00 next day)
   datetime shifted = ServerToNyTime(serverBarTime) + 7 * 3600;
   MqlDateTime dt;
   TimeToStruct(shifted, dt);
   return dt.year * 10000 + dt.mon * 100 + dt.day;
}

long Xau8hBucketId(const datetime serverBarTime)
{
   datetime shifted = ServerToNyTime(serverBarTime) + 7 * 3600;
   MqlDateTime dt;
   TimeToStruct(shifted, dt);
   long dayKey = (long)dt.year * 10000L + (long)dt.mon * 100L + (long)dt.day;
   long bIdx   = (long)(dt.hour / 8); // 0, 1, 2 (each 8 hours on NY trading day)
   return dayKey * 10L + bIdx;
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
   datetime nyTs = ServerToNyTime(serverBarTime);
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

   // 3. Optional live AuLab /api/macro-calendar RED guard (CPI, FOMC, PCE, NFP)
   PollAuLabMacroHttpIfEnabled();
   if(g_httpMacroRed)
   {
      reasonOut = "红灯·AuLab宏观核弹";
      return true;
   }
   return false;
}

//+------------------------------------------------------------------+
//| Broker specs, lot quantization & dynamic IAR sizing              |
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

double PriceValuePerLot()
{
   double tickSize = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double tickVal  = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double cSize    = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_CONTRACT_SIZE);
   if(tickSize > 0.0 && tickVal > 0.0) return tickVal / tickSize;
   return MathMax(1.0, cSize);
}

double QuantizePositiveLots(const double rawLots, const double capLots)
{
   double minLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double maxLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double step   = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(minLot <= 0.0) minLot = 0.04;
   if(step   <= 0.0) step   = 0.04;
   if(maxLot <= 0.0) maxLot = 100.0;

   double hi = MathMin(maxLot, MathMax(minLot, capLots));
   double clamped = MathMax(minLot, MathMin(hi, rawLots));
   // Round to nearest valid broker step (min 1 step = minLot when leg is active)
   double steps = MathRound((clamped - minLot) / step);
   if(steps < 0.0) steps = 0.0;
   double res = minLot + steps * step;
   if(res > hi + 1e-9) res -= step;
   return NormalizeDouble(MathMax(minLot, MathMin(hi, res)), 2);
}

double QuantizeDeltaLots(const double rawLots)
{
   double minLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double maxLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double step   = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(minLot <= 0.0) minLot = 0.04;
   if(step   <= 0.0) step   = 0.04;
   if(maxLot <= 0.0) maxLot = 100.0;
   double a = MathAbs(rawLots);
   if(a < minLot * 0.5) return 0.0;
   double steps = MathRound(a / step);
   double res = MathMin(maxLot, steps * step);
   if(res + 1e-9 < minLot) return 0.0;
   return NormalizeDouble(res, 2);
}

double CalcDynamicLegLots(const double atrVal, const double baseRiskPct, const double iarRank, const double convMult)
{
   if(!InpUseDynamicSizing)
      return QuantizePositiveLots(InpFixedLotsPerLeg, InpMaxLotsPerLeg);
   if(atrVal <= 1e-9) return 0.0;

   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   double perPrice = PriceValuePerLot();
   if(equity <= 0.0 || perPrice <= 1e-9) return 0.0;

   // IAR inverse volatility quantile scaling: [0.5x .. 1.5x] * InpRiskScale
   double effRiskPct = baseRiskPct * (1.5 - MathMax(0.0, MathMin(1.0, iarRank))) * MathMax(0.1, InpRiskScale);
   double riskMoney  = equity * (effRiskPct / 100.0);
   double idealLots  = (riskMoney / (atrVal * perPrice)) * MathMax(0.25, MathMin(1.0, convMult));
   return QuantizePositiveLots(idealLots, InpMaxLotsPerLeg);
}

//+------------------------------------------------------------------+
//| Causal Math Helpers: Wilder ATR, Midrank, SuperTrend             |
//+------------------------------------------------------------------+
bool BuildWilderAtr(const double &h[], const double &l[], const double &c[], const int n, const int period, double &out[])
{
   if(n <= period + 1) return false;
   ArrayResize(out, n);
   ArrayInitialize(out, 0.0);
   double sum = 0.0;
   for(int i = 1; i <= period; i++)
   {
      double tr = MathMax(h[i], c[i - 1]) - MathMin(l[i], c[i - 1]);
      sum += tr;
   }
   out[period] = sum / period;
   double alpha = 1.0 / (double)period;
   for(int i = period + 1; i < n; i++)
   {
      double tr = MathMax(h[i], c[i - 1]) - MathMin(l[i], c[i - 1]);
      out[i] = out[i - 1] * (1.0 - alpha) + tr * alpha;
   }
   return true;
}

double ComputeMidrank(const double &arr[], const int endIdx, const int winLen, const double curVal)
{
   int start = endIdx - winLen + 1;
   if(start < 0 || winLen <= 0) return 0.5;
   double score = 0.0;
   int valid = 0;
   for(int i = start; i <= endIdx; i++)
   {
      if(arr[i] <= 0.0) continue;
      valid++;
      if(arr[i] < curVal) score += 1.0;
      else if(MathAbs(arr[i] - curVal) <= 1e-12) score += 0.5;
   }
   if(valid <= 0) return 0.5;
   return score / (double)valid;
}

void RunSuperTrendSeries(const double &h[], const double &l[], const double &c[], const double &atr[],
                         const int n, const int startIdx, const double mult,
                         int &dirOut, int &flipOut, double &lineOut)
{
   dirOut = 0; flipOut = 0; lineOut = 0.0;
   if(n <= startIdx + 2) return;

   int dir = -1;
   double upper = (h[startIdx] + l[startIdx]) * 0.5 + mult * atr[startIdx];
   double lower = (h[startIdx] + l[startIdx]) * 0.5 - mult * atr[startIdx];

   for(int i = startIdx + 1; i < n; i++)
   {
      double mid = (h[i] + l[i]) * 0.5;
      double bUp = mid + mult * atr[i];
      double bLo = mid - mult * atr[i];
      upper = (c[i - 1] <= upper) ? MathMin(bUp, upper) : bUp;
      lower = (c[i - 1] >= lower) ? MathMax(bLo, lower) : bLo;
      int prevDir = dir;
      if(dir < 0 && c[i] > upper) dir = 1;
      else if(dir > 0 && c[i] < lower) dir = -1;
      if(i == n - 1)
      {
         dirOut  = dir;
         flipOut = (dir != prevDir) ? dir : 0;
         lineOut = (dir > 0) ? lower : upper;
      }
   }
}

//+------------------------------------------------------------------+
//| Master Causal Evaluation of All 3 Orthogonal Legs                |
//+------------------------------------------------------------------+
bool ComputeAllIndicatorsAndSignals()
{
   // Fetch 750 closed H1 bars (~32 trading days -> ~95 sealed 8H bars, plenty for 8H ATR20 + IAR30)
   const int NEED = 750;
   MqlRates rates[];
   ArraySetAsSeries(rates, false); // chronological: 0 = oldest, count-1 = latest CLOSED H1 bar
   int copied = CopyRates(_Symbol, InpTimeframe, 1, NEED, rates);
   if(copied < 400) return false;

   double o[], h[], l[], c[];
   ArrayResize(o, copied); ArrayResize(h, copied);
   ArrayResize(l, copied); ArrayResize(c, copied);
   for(int i = 0; i < copied; i++)
   {
      o[i] = rates[i].open;
      h[i] = rates[i].high;
      l[i] = rates[i].low;
      c[i] = rates[i].close;
   }

   double atr14[], atr5[], atr20[];
   if(!BuildWilderAtr(h, l, c, copied, 14, atr14)) return false;
   if(!BuildWilderAtr(h, l, c, copied, 5,  atr5))  return false;
   if(!BuildWilderAtr(h, l, c, copied, 20, atr20)) return false;

   int last = copied - 1;
   g_atr14 = atr14[last];
   if(g_atr14 <= 1e-12 || atr20[last] <= 1e-12) return false;

   // 1h IAR midrank over prior 100 bars (strictly causal: exclude current bar -> last-100..last-1)
   g_iarRank1h = ComputeMidrank(atr14, last - 1, 100, g_atr14);

   // --- LEG 1: First-2h IB x CLV(6) Linear Conviction + Wide SuperTrend(14, 4.5) ---
   RunSuperTrendSeries(h, l, c, atr14, copied, 15, 4.5, g_st1hDir, g_st1hFlip, g_st1hLine);

   int curDay = XauTradingDayKey(rates[last].time);
   int ibCount = 0;
   double ibHi = 0.0, ibLo = 0.0;
   bool sawPriorDay = false;
   for(int i = last; i >= 0; i--)
   {
      int d = XauTradingDayKey(rates[i].time);
      if(d != curDay) { sawPriorDay = true; break; }
   }
   // Walk forward through current day bars to capture exact first 2 bars
   int dayStartIdx = last;
   while(dayStartIdx > 0 && XauTradingDayKey(rates[dayStartIdx - 1].time) == curDay)
      dayStartIdx--;
   ibCount = last - dayStartIdx + 1;
   g_ibReady = (sawPriorDay && ibCount >= 2);
   if(g_ibReady)
   {
      ibHi = MathMax(h[dayStartIdx], h[dayStartIdx + 1]);
      ibLo = MathMin(l[dayStartIdx], l[dayStartIdx + 1]);
   }
   g_ibHigh = ibHi; g_ibLow = ibLo;

   double clvSum = 0.0;
   for(int k = last - 5; k <= last; k++)
   {
      if(h[k] > l[k]) clvSum += (2.0 * c[k] - h[k] - l[k]) / (h[k] - l[k]);
   }
   g_clv6 = clvSum / 6.0;
   g_convScale = MathMin(1.0, MathMax(0.50, MathAbs(g_clv6) / 0.50));

   int sig1 = 0;
   if(g_ibReady && ibCount > 2)
   {
      if(c[last - 1] <= g_ibHigh && c[last] > g_ibHigh && g_clv6 > 0.0) sig1 = 1;
      else if(c[last - 1] >= g_ibLow && c[last] < g_ibLow && g_clv6 < 0.0) sig1 = -1;
   }
   g_legSignal[0] = sig1;

   // --- LEG 2: +0h Sealed 8H Contango x Qstick(6) + 8H SuperTrend(10, 2.5) ---
   // Aggregate closed H1 bars chronologically into 8H trading-day buckets
   double mo[], mh[], ml[], mc[];
   long mbId[];
   int mCount = 0;
   ArrayResize(mo, 120); ArrayResize(mh, 120); ArrayResize(ml, 120); ArrayResize(mc, 120); ArrayResize(mbId, 120);

   long curB = -1;
   double bo = 0, bh = 0, bl = 0, bc = 0;
   bool firstPartialSkipped = false;
   for(int i = 0; i < copied; i++)
   {
      long bid = Xau8hBucketId(rates[i].time);
      if(bid != curB)
      {
         if(curB >= 0)
         {
            if(firstPartialSkipped && mCount < 120)
            {
               mo[mCount] = bo; mh[mCount] = bh; ml[mCount] = bl; mc[mCount] = bc; mbId[mCount] = curB;
               mCount++;
            }
            firstPartialSkipped = true;
         }
         curB = bid;
         bo = o[i]; bh = h[i]; bl = l[i]; bc = c[i];
      }
      else
      {
         bh = MathMax(bh, h[i]);
         bl = MathMin(bl, l[i]);
         bc = c[i];
      }
   }
   // Check if the latest closed H1 bar sealed its 8H bucket (i.e. current live bar 0 is in a NEW bucket, OR hour+1 enters new bucket)
   datetime liveBarTime = iTime(_Symbol, InpTimeframe, 0);
   long liveBucket = (liveBarTime > 0) ? Xau8hBucketId(liveBarTime) : Xau8hBucketId(rates[last].time + 3600);
   bool sealedNow = (curB >= 0 && firstPartialSkipped && liveBucket != curB);
   if(sealedNow && mCount < 120)
   {
      mo[mCount] = bo; mh[mCount] = bh; ml[mCount] = bl; mc[mCount] = bc; mbId[mCount] = curB;
      mCount++;
   }

   g_sealed8hNow = false;
   g_legSignal[1] = 0;
   g_st8hFlip = 0;
   if(mCount >= 55)
   {
      double matr14[], matr5[], matr20[], matr10[];
      if(BuildWilderAtr(mh, ml, mc, mCount, 14, matr14) &&
         BuildWilderAtr(mh, ml, mc, mCount, 5,  matr5) &&
         BuildWilderAtr(mh, ml, mc, mCount, 20, matr20) &&
         BuildWilderAtr(mh, ml, mc, mCount, 10, matr10))
      {
         int mlst = mCount - 1;
         g_atr14_8h   = matr14[mlst];
         g_iarRank8h  = ComputeMidrank(matr14, mlst - 1, 30, g_atr14_8h);
         g_contango8h = (matr20[mlst] > 1e-12) ? (matr5[mlst] / matr20[mlst]) : 1.0;

         int stDir8 = 0, stFlip8 = 0; double stLine8 = 0.0;
         RunSuperTrendSeries(mh, ml, mc, matr10, mCount, 11, 2.5, stDir8, stFlip8, stLine8);
         g_st8hDir  = stDir8;
         g_st8hLine = stLine8;

         long latestSealedId = mbId[mlst];
         if(latestSealedId > g_last8hBucketId)
         {
            g_sealed8hNow = true;
            g_st8hFlip = stFlip8;

            int side8 = (mc[mlst] > mh[mlst - 1]) ? 1 : ((mc[mlst] < ml[mlst - 1]) ? -1 : 0);
            if(side8 != 0 && g_contango8h < 0.85)
            {
               double sma24 = 0.0;
               for(int k = mlst - 23; k <= mlst; k++) sma24 += mc[k];
               sma24 /= 24.0;
               double qsum6 = 0.0;
               for(int k = mlst - 5; k <= mlst; k++) qsum6 += (mc[k] - mo[k]);
               if((double)side8 * (mc[mlst] - sma24) > 0.0 && (double)side8 * qsum6 > 0.0)
                  g_legSignal[1] = side8;
            }
            g_last8hBucketId = latestSealedId;
         }
      }
   }

   // --- LEG 3: 1h ATR Contango x TR Drift Chandelier (5.0 ATR) ---
   double sma48Sum = 0.0;
   for(int k = last - 47; k <= last; k++) sma48Sum += c[k];
   g_sma48 = sma48Sum / 48.0;
   g_contango1h = atr5[last] / atr20[last];

   double trSum10 = 0.0, bodySum10 = 0.0;
   for(int k = last - 9; k <= last; k++)
   {
      trSum10   += MathMax(h[k], c[k - 1]) - MathMin(l[k], c[k - 1]);
      bodySum10 += (c[k] - o[k]);
   }
   g_trDrift10 = (trSum10 > 1e-12) ? (bodySum10 / trSum10) : 0.0;

   int sig3 = 0;
   int pb3 = (c[last] > h[last - 1]) ? 1 : ((c[last] < l[last - 1]) ? -1 : 0);
   if(pb3 != 0 && g_contango1h < 0.85 && (double)pb3 * (c[last] - g_sma48) > 0.0 && (double)pb3 * g_trDrift10 >= 0.35)
      sig3 = pb3;
   g_legSignal[2] = sig3;

   g_indReady = true;
   return true;
}

//+------------------------------------------------------------------+
//| Netting Position Sync + Server-Side Catastrophe SL & Breakeven   |
//+------------------------------------------------------------------+
double GetActualNetLots(double &avgPxOut, double &floatPnlOut, double &curSlOut)
{
   avgPxOut = 0.0; floatPnlOut = 0.0; curSlOut = 0.0;
   double net = 0.0, weightedPx = 0.0, absVol = 0.0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket)) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if(InpMagicNumber > 0 && (ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) continue;

      long ptype = PositionGetInteger(POSITION_TYPE);
      double vol = PositionGetDouble(POSITION_VOLUME);
      double px  = PositionGetDouble(POSITION_PRICE_OPEN);
      double sl  = PositionGetDouble(POSITION_SL);
      floatPnlOut += PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
      net += (ptype == POSITION_TYPE_BUY) ? vol : -vol;
      weightedPx += vol * px;
      absVol += vol;
      if(sl > 0.0) curSlOut = sl;
   }
   if(absVol > 0.0) avgPxOut = weightedPx / absVol;
   return NormalizeDouble(net, 2);
}

double ComputeTargetNetLots()
{
   double rawSum = 0.0;
   bool en[3] = { InpEnableLeg1_First2hIb, InpEnableLeg2_Mtf8hCont, InpEnableLeg3_ContangoTr };
   for(int i = 0; i < 3; i++)
      if(en[i] && g_vPos[i] != 0) rawSum += g_vLots[i];

   double capped = MathMax(-InpMaxNetLots, MathMin(InpMaxNetLots, rawSum));
   double q = QuantizeDeltaLots(capped);
   return (capped >= 0.0) ? q : -q;
}

void SyncNettingPosition()
{
   double targetNet = ComputeTargetNetLots();
   double avgPx = 0.0, floatPnl = 0.0, curSl = 0.0;
   double actualNet = GetActualNetLots(avgPx, floatPnl, curSl);
   double delta = NormalizeDouble(targetNet - actualNet, 2);
   double absDelta = QuantizeDeltaLots(delta);
   if(absDelta <= 0.0) return;

   bool isIncreasing = (MathAbs(targetNet) > MathAbs(actualNet) + 1e-6) || (targetNet * actualNet < 0.0);
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   if(isIncreasing && InpMaxSpreadPoints > 0 && spread > InpMaxSpreadPoints)
   {
      PrintFormat("[AuLab NetPro3] 点差过高 %d > %d，暂缓加仓(平仓不受限)", spread, InpMaxSpreadPoints);
      return;
   }

   bool ok = false;
   if(targetNet == 0.0 && actualNet != 0.0)
   {
      if(InpMagicNumber == 0)
         ok = g_trade.PositionClose(_Symbol, InpSlippagePoints);
      else
      {
         ok = true;
         for(int i = PositionsTotal() - 1; i >= 0; i--)
         {
            ulong tk = PositionGetTicket(i);
            if(tk == 0 || !PositionSelectByTicket(tk)) continue;
            if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
            if((ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) continue;
            if(!g_trade.PositionClose(tk, InpSlippagePoints)) ok = false;
         }
      }
   }
   else if(delta > 0.0)
      ok = g_trade.Buy(absDelta, _Symbol, 0.0, 0.0, 0.0, "AuLab_NetPro3_Sync");
   else
      ok = g_trade.Sell(absDelta, _Symbol, 0.0, 0.0, 0.0, "AuLab_NetPro3_Sync");

   if(!ok)
      PrintFormat("[AuLab NetPro3] 净额同步失败 target=%.2f actual=%.2f delta=%.2f ret=%u",
                  targetNet, actualNet, delta, g_trade.ResultRetcode());
   else
      PrintFormat("[AuLab NetPro3] 净额同步完成 %.2f -> %.2f (delta=%+.2f)", actualNet, targetNet, delta);
}

void ApplyServerSafetyGuards(const bool isMacroRed)
{
   if(g_atr14 <= 1e-12) return;
   double avgPx = 0.0, floatPnl = 0.0, curSl = 0.0;
   double actualNet = GetActualNetLots(avgPx, floatPnl, curSl);
   if(MathAbs(actualNet) < 1e-6 || avgPx <= 0.0)
   {
      g_lastServerSl = 0.0;
      return;
   }

   int side = (actualNet > 0.0) ? 1 : -1;
   double perPrice = PriceValuePerLot();
   double pt = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   int digits = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   double stopLvl = (double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * pt;
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double mkt = (side > 0) ? bid : ask;

   // 1. Server-side Catastrophe SL distance = min(InpCatastropheSlAtr * ATR14, MaxLossUsd / position_value_per_price)
   double dist = 0.0;
   if(InpCatastropheSlAtr > 0.0) dist = InpCatastropheSlAtr * g_atr14;
   if(InpMaxLossUsd > 0.0 && perPrice > 1e-9)
   {
      double usdDist = InpMaxLossUsd / (MathAbs(actualNet) * perPrice);
      dist = (dist > 0.0) ? MathMin(dist, usdDist) : usdDist;
   }
   if(dist <= 0.0) return;

   double desiredSl = (side > 0) ? (avgPx - dist) : (avgPx + dist);

   // 2. Macro RED breakeven upgrade: if floating profit >= trigger ATR, pull server SL to breakeven
   if(isMacroRed && InpMacroBreakevenOnRed)
   {
      double unrealDist = (double)side * (mkt - avgPx);
      if(unrealDist >= InpBreakevenTriggerAtr * g_atr14)
      {
         double beSl = avgPx + (double)side * (2.0 * pt);
         if(side > 0) desiredSl = MathMax(desiredSl, beSl);
         else         desiredSl = MathMin(desiredSl, beSl);
      }
   }

   // Respect broker stops level and never loosen an already tighter valid SL on the same side
   if(side > 0)
   {
      desiredSl = MathMin(desiredSl, bid - stopLvl - 5.0 * pt);
      if(curSl > 0.0 && curSl < bid) desiredSl = MathMax(desiredSl, curSl);
   }
   else
   {
      desiredSl = MathMax(desiredSl, ask + stopLvl + 5.0 * pt);
      if(curSl > 0.0 && curSl > ask) desiredSl = MathMin(desiredSl, curSl);
   }
   desiredSl = NormalizeDouble(desiredSl, digits);
   g_lastServerSl = desiredSl;

   if(curSl > 0.0 && MathAbs(desiredSl - curSl) < 10.0 * pt) return;

   // Apply to matching position(s)
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || !PositionSelectByTicket(tk)) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if(InpMagicNumber > 0 && (ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) continue;
      double tp = PositionGetDouble(POSITION_TP);
      if(g_trade.PositionModify(tk, desiredSl, tp))
         PrintFormat("[AuLab NetPro3] 服务端防线已更新 SL=%.2f (%s)", desiredSl, isMacroRed ? "红灯保本/灾备" : "灾害硬止损");
   }
}

void ReconcileExternalOrCatastropheClose()
{
   double avgPx = 0.0, floatPnl = 0.0, curSl = 0.0;
   double actualNet = GetActualNetLots(avgPx, floatPnl, curSl);
   int curSign = (actualNet > 0.0) ? 1 : ((actualNet < 0.0) ? -1 : 0);

   if(g_hadRealPos && curSign == 0 && g_lastRealSign != 0)
   {
      double virtNet = ComputeTargetNetLots();
      if(virtNet * (double)g_lastRealSign > 0.0)
      {
         for(int i = 0; i < 3; i++)
         {
            if(g_vPos[i] == g_lastRealSign) ClearLeg(i);
         }
         PrintFormat("[AuLab NetPro3] 检测到服务端灾害硬止损或手动平仓，已自动同步清空同向虚拟腿防重开！");
         SaveVirtualState();
      }
   }
   g_hadRealPos   = (curSign != 0);
   g_lastRealSign = curSign;
}

//+------------------------------------------------------------------+
//| Dark Chinese Institutional HUD & Chart Lines                     |
//+------------------------------------------------------------------+
string FormatCountdown(const datetime barOpen)
{
   int secPerBar = PeriodSeconds(InpTimeframe);
   if(barOpen <= 0 || secPerBar <= 0) return "--:--";
   long rem = (long)barOpen + (long)secPerBar - (long)TimeCurrent();
   if(rem < 0) rem = 0;
   return StringFormat("%02d:%02d", (int)(rem / 60), (int)(rem % 60));
}

void UpsertHudBg(const string name, const int x, const int y, const int w, const int h)
{
   if(ObjectFind(0, name) < 0)
   {
      ObjectCreate(0, name, OBJ_RECTANGLE_LABEL, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_BGCOLOR, C'14,18,28');
      ObjectSetInteger(0, name, OBJPROP_BORDER_COLOR, C'68,84,116');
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

void UpsertHLine(const string name, const double price, const color clr, const ENUM_LINE_STYLE style, const string label)
{
   if(!InpShowChartLines || price <= 0.0)
   {
      if(ObjectFind(0, name) >= 0) ObjectDelete(0, name);
      return;
   }
   if(ObjectFind(0, name) < 0)
   {
      ObjectCreate(0, name, OBJ_HLINE, 0, 0, price);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   }
   ObjectSetDouble(0, name, OBJPROP_PRICE, price);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetInteger(0, name, OBJPROP_STYLE, style);
   ObjectSetString(0, name, OBJPROP_TEXT, label);
}

string LegHudRow(const int idx, const string title, const bool enabled)
{
   if(!enabled) return StringFormat("%s: 已停用", title);
   if(g_vPos[idx] == 0) return StringFormat("%s: 空仓待机", title);
   return StringFormat("%s: %s %+.2f手 @ %.1f | 离场线 %.1f",
                       title, g_vPos[idx] > 0 ? "多" : "空", g_vLots[idx], g_vEntry[idx], g_vStop[idx]);
}

void RenderDashboard()
{
   if(MQLInfoInteger(MQL_TESTER) && !MQLInfoInteger(MQL_VISUAL_MODE)) return;
   string pfx = HudPrefix();
   double avgPx = 0.0, floatPnl = 0.0, curSl = 0.0;
   double actualNet = GetActualNetLots(avgPx, floatPnl, curSl);
   double targetNet = ComputeTargetNetLots();
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);

   // Chart reference lines
   UpsertHLine(pfx + "Line_SrvSL", curSl, clrOrangeRed, STYLE_SOLID, "服务端灾害/保本止损");
   UpsertHLine(pfx + "Line_ST1h",  (g_vPos[0] != 0) ? g_st1hLine : 0.0, clrDodgerBlue, STYLE_DOT, "腿1 ST(4.5)离场线");
   UpsertHLine(pfx + "Line_ST8h",  (g_vPos[1] != 0) ? g_st8hLine : 0.0, clrViolet, STYLE_DOT, "腿2 8H-ST(2.5)离场线");
   UpsertHLine(pfx + "Line_Ch3",   (g_vPos[2] != 0) ? g_vStop[2] : 0.0, clrGold, STYLE_DASH, "腿3 5ATR吊灯线");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx + "Hud_");
      Comment(StringFormat("AuLab NetPro3 | 目标:%+.2f 实际:%+.2f | 浮盈:%+.1f | 灾损:%.1f | %s | %s",
                           targetNet, actualNet, floatPnl, curSl, g_macroStatusTxt, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Hud_Bg", 14, 24, 620, 246);
   string modeTag = InpUseDynamicSizing
      ? StringFormat("动态IAR×%.2f · 上限%.2f手", InpRiskScale, InpMaxNetLots)
      : StringFormat("固定%.2f/腿 · 上限%.2f手", InpFixedLotsPerLeg, InpMaxNetLots);
   UpsertHudLabel(pfx + "Hud_T", 26, 32,
                  StringFormat("AuLab 机构孵化版 3合1动态Netting  |  %s · %s  |  %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  clrGold, 9, true);

   color netClr = (actualNet > 0.0) ? clrLimeGreen : ((actualNet < 0.0) ? clrTomato : clrSilver);
   UpsertHudLabel(pfx + "Hud_Net", 26, 58,
                  StringFormat("净持仓: 实际 %+.2f手 / 目标 %+.2f手  |  浮盈: %+.2f USD  |  服务端SL: %.1f",
                               actualNet, targetNet, floatPnl, curSl),
                  netClr, 9, true);

   UpsertHudLabel(pfx + "Hud_L1", 26, 86,
                  LegHudRow(0, "腿1 首2hIB×CLV ", InpEnableLeg1_First2hIb),
                  g_vPos[0] > 0 ? clrMediumSeaGreen : (g_vPos[0] < 0 ? clrTomato : clrLightSteelBlue), 9);
   UpsertHudLabel(pfx + "Hud_L2", 26, 110,
                  LegHudRow(1, "腿2 8H升水×Qst", InpEnableLeg2_Mtf8hCont),
                  g_vPos[1] > 0 ? clrMediumSeaGreen : (g_vPos[1] < 0 ? clrTomato : clrLightSteelBlue), 9);
   UpsertHudLabel(pfx + "Hud_L3", 26, 134,
                  LegHudRow(2, "腿3 1h升水×TR ", InpEnableLeg3_ContangoTr),
                  g_vPos[2] > 0 ? clrMediumSeaGreen : (g_vPos[2] < 0 ? clrTomato : clrLightSteelBlue), 9);

   UpsertHudLabel(pfx + "Hud_Ind", 26, 162,
                  StringFormat("1h ATR:%.1f(IAR%.0f%%) CLV:%.2f | 8H升水:%.2f | 1h升水:%.2f TR漂移:%.2f",
                               g_atr14, g_iarRank1h * 100.0, g_clv6, g_contango8h, g_contango1h, g_trDrift10),
                  clrDeepSkyBlue, 9);

   bool isRed = (StringFind(g_macroStatusTxt, "红灯") >= 0);
   UpsertHudLabel(pfx + "Hud_Mac", 26, 188,
                  StringFormat("宏观守卫: %s%s  |  点差:%d/%d  |  倒计时:%s",
                               g_macroStatusTxt, InpMacroBreakevenOnRed ? "(含保本)" : "", spread, InpMaxSpreadPoints, cd),
                  isRed ? clrOrangeRed : clrMediumSeaGreen, 9, isRed);

   UpsertHudLabel(pfx + "Hud_Foot", 26, 214,
                  StringFormat("灾备硬损: %.1fATR / $%.0f兜底  |  净值:$%.0f  |  Magic:%I64u (%s)",
                               InpCatastropheSlAtr, InpMaxLossUsd, AccountInfoDouble(ACCOUNT_EQUITY),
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
   if(InpMaxLotsPerLeg <= 0.0 || InpMaxNetLots < InpMaxLotsPerLeg)
   {
      Alert("[AuLab NetPro3] InpMaxNetLots 必须 >= InpMaxLotsPerLeg！");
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
      ComputeAllIndicatorsAndSignals();
      IsMacroEntryBlocked(TimeCurrent(), g_macroStatusTxt);
   }

   double avgPx = 0.0, floatPnl = 0.0, curSl = 0.0;
   double actualNet = GetActualNetLots(avgPx, floatPnl, curSl);
   g_hadRealPos   = (MathAbs(actualNet) > 1e-6);
   g_lastRealSign = (actualNet > 0.0) ? 1 : ((actualNet < 0.0) ? -1 : 0);

   g_initialized = true;
   SaveVirtualState();
   RenderDashboard();
   PrintFormat("[AuLab NetPro3 v2.0] Ready %s %s | Dyn=%s Scale=%.2f MaxLeg=%.2f MaxNet=%.2f CatSL=%.1fATR/$%.0f Magic=%I64u",
               _Symbol, EnumToString(InpTimeframe), InpUseDynamicSizing ? "ON" : "OFF",
               InpRiskScale, InpMaxLotsPerLeg, InpMaxNetLots, InpCatastropheSlAtr, InpMaxLossUsd, InpMagicNumber);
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

   // Detect external/catastrophe-SL close immediately on tick
   ReconcileExternalOrCatastropheClose();

   datetime barTime = iTime(_Symbol, InpTimeframe, 1);
   if(barTime <= 0 || barTime == g_lastBarTime)
   {
      datetime nowTs = TimeCurrent();
      if(nowTs != g_lastHudTs)
      {
         g_lastHudTs = nowTs;
         bool isRedNow = IsMacroEntryBlocked(nowTs, g_macroStatusTxt);
         if(isRedNow && InpMacroBreakevenOnRed && g_indReady)
            ApplyServerSafetyGuards(true);
         RenderDashboard();
      }
      return;
   }

   if(!ComputeAllIndicatorsAndSignals()) return;
   g_lastBarTime = barTime;

   double closePx = iClose(_Symbol, InpTimeframe, 1);
   if(closePx <= 0.0 || g_atr14 <= 1e-12) return;

   int dayKey = XauTradingDayKey(barTime);
   bool macroBlocked = IsMacroEntryBlocked(TimeCurrent(), g_macroStatusTxt);

   // 1. Evaluate virtual EXITS on all 3 legs (NEVER blocked by macro guard!)
   // Leg 0 (First-2h IB): Wide 1h SuperTrend(14, 4.5) flip exit
   if(g_vPos[0] != 0)
   {
      g_vStop[0] = g_st1hLine;
      if(g_st1hFlip == -g_vPos[0]) ClearLeg(0);
   }

   // Leg 1 (8H Contango Qstick): 8H SuperTrend(10, 2.5) flip exit on 8H seal
   if(g_vPos[1] != 0)
   {
      if(g_st8hLine > 0.0) g_vStop[1] = g_st8hLine;
      if(g_sealed8hNow && g_st8hFlip == -g_vPos[1]) ClearLeg(1);
   }

   // Leg 2 (1h Contango TR Drift): Pure 5.0 ATR close-based Chandelier exit
   if(g_vPos[2] != 0)
   {
      if(!g_vPeakReady[2]) { g_vPeak[2] = closePx; g_vPeakReady[2] = true; }
      else g_vPeak[2] = (g_vPos[2] > 0) ? MathMax(g_vPeak[2], closePx) : MathMin(g_vPeak[2], closePx);
      double w = 5.0 * g_atr14;
      g_vStop[2] = (g_vPos[2] > 0) ? (g_vPeak[2] - w) : (g_vPeak[2] + w);
      if((double)g_vPos[2] * (g_vPeak[2] - closePx) >= w) ClearLeg(2);
   }

   // 2. Clear any user-disabled legs regardless of macro state, then evaluate NEW ENTRIES if GREEN
   if(!InpEnableLeg1_First2hIb)  ClearLeg(0);
   if(!InpEnableLeg2_Mtf8hCont)  ClearLeg(1);
   if(!InpEnableLeg3_ContangoTr) ClearLeg(2);

   if(!macroBlocked)
   {
      // Leg 0: First-2h IB x CLV (max 1 entry per day, flat only)
      if(InpEnableLeg1_First2hIb && g_vPos[0] == 0 && g_legSignal[0] != 0 && g_vLastDay[0] != dayKey)
      {
         double lots0 = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, g_convScale);
         if(lots0 > 0.0)
         {
            g_vPos[0]     = g_legSignal[0];
            g_vLots[0]    = (double)g_vPos[0] * lots0;
            g_vEntry[0]   = closePx;
            g_vStop[0]    = g_st1hLine;
            g_vLastDay[0] = dayKey;
         }
      }

      // Leg 1: 8H Contango x Qstick (evaluated on 8H seal, max 1 entry per day, flat only)
      if(InpEnableLeg2_Mtf8hCont && g_sealed8hNow && g_vPos[1] == 0 && g_legSignal[1] != 0 && g_vLastDay[1] != dayKey)
      {
         double lots1 = CalcDynamicLegLots(g_atr14_8h, 0.50, g_iarRank8h, 1.0);
         if(lots1 > 0.0)
         {
            g_vPos[1]     = g_legSignal[1];
            g_vLots[1]    = (double)g_vPos[1] * lots1;
            g_vEntry[1]   = closePx;
            g_vStop[1]    = g_st8hLine;
            g_vLastDay[1] = dayKey;
         }
      }

      // Leg 2: 1h Contango x TR Drift (max 1 entry per day, flat only — matches pure Chandelier Python)
      if(InpEnableLeg3_ContangoTr && g_vPos[2] == 0 && g_legSignal[2] != 0 && g_vLastDay[2] != dayKey)
      {
         double lots2 = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, 1.0);
         if(lots2 > 0.0)
         {
            g_vPos[2]       = g_legSignal[2];
            g_vLots[2]      = (double)g_vPos[2] * lots2;
            g_vEntry[2]     = closePx;
            g_vPeak[2]      = closePx;
            g_vPeakReady[2] = false;
            g_vStop[2]      = closePx - (double)g_vPos[2] * 5.0 * g_atr14;
            g_vLastDay[2]   = dayKey;
         }
      }
   }

   // 3. Reconcile net target lots with MT5 Netting position & update server safety SL
   SyncNettingPosition();
   ApplyServerSafetyGuards(macroBlocked);

   double avgPx = 0.0, floatPnl = 0.0, curSl = 0.0;
   double actualNet = GetActualNetLots(avgPx, floatPnl, curSl);
   g_hadRealPos   = (MathAbs(actualNet) > 1e-6);
   g_lastRealSign = (actualNet > 0.0) ? 1 : ((actualNet < 0.0) ? -1 : 0);

   SaveVirtualState();
   RenderDashboard();
}
//+------------------------------------------------------------------+
