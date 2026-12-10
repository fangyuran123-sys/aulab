//+------------------------------------------------------------------+
//|                         AuLab_NettingPro3in1_Dynamic_XAU_1h.mq5  |
//|  AuLab 机构孵化版 · 3合1动态仓位 Netting 主控EA (Trio-B 7/7全正)  |
//|  Leg 1: 首2小时 IB × CLV 线性信念 + 1h SuperTrend(14, 4.5)       |
//|  Leg 2: 8H 波动率升水 × Qstick(6) + 8H SuperTrend(10, 2.5) (+0h) |
//|  Leg 3: 1h ATR 升水 × TR 漂移 + 5.0 ATR 收盘吊灯                 |
//|  动态 IAR 0.04步长 + 净额抵消 + 离线非农/周一守卫 + 服务端灾害硬止损 |
//+------------------------------------------------------------------+
// v2.12: virtual-book conservation on reduce-only exits, MaintainProtection retcode check, single-instance lock.
#property copyright "AuLab Quantitative Platform"
#property version   "2.12"
#property description "AuLab 3合1动态Netting EA (独立版 · 首2hIB + 8H升水Qstick + 1h升水TR · 0.04步长动态IAR · 灾害硬止损)"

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

input bool            InpAllowMinLotUpscale    = true;
input double          InpMaxUpscaleRatio        = 2.0;
input double          InpMinFreeMarginPct       = 25.0;

input double          InpMaxTotalLots          = 0.24;

//--- 2. 服务端灾害硬止损 & 离线宏观守卫 (零网络依赖，无需WebRequest)
input double          InpCatastropheSlAtr      = 8.0;          // 服务端灾害硬止损倍数 (ATR14, 0=关闭; 平时由收盘线平仓，防黑天鹅/断网)
input double          InpMaxLossUsd            = 1200.0;       // 服务端单笔灾害绝对兜底上限 (USD, 0=不限; 与ATR硬损取更紧者)
input bool            InpBlockNfpWindow        = true;         // 每月首周五非农前后禁开新仓 (美东 07:30-09:00，不影响老仓)
input bool            InpBlockMondayOpen       = true;         // 周一开盘首小时薄流动性禁开新仓 (美东周日 18:00-19:00)
input int             InpBrokerUtcOffsetHours  = 2;            // 券商服务器相对 UTC 偏移 (冬令时+2 / 夏令时+3 / 纯UTC填0)

input bool            InpAllowTakeoverManual   = false;

input bool            InpAutoBrokerUtcOffset   = true;
input int             InpBrokerDstMode         = 1; // 0=Fixed, 1=EET/EEST (EU DST), 2=US DST

//--- 3. 实盘执行与可视化
input ulong           InpMagicNumber           = 0; // Netting deal attribution; manual takeover requires explicit opt-in.
input int             InpMaxSpreadPoints       = 80;           // 开仓/加仓最大允许点差 (Points, 0=不限; 平仓/减仓不受限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示左上角暗色中文机构总控 HUD
input bool            InpShowChartLines        = true;         // 图表绘制三腿离场线与服务端灾害防线

//--- Global runtime & trade state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
bool                    g_indReady       = false;
datetime                g_lastHudTs      = 0;
string                  g_macroStatusTxt = "绿灯常规";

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

double                  g_contango1h     = 1.0;
double                  g_trDrift10      = 0.0;
double                  g_sma48          = 0.0;

//--- Virtual state for 3 orthogonal legs (0=First2hIB, 1=Mtf8hContango, 2=Contango1hTR)
int                     g_vPos[3];
double                  g_vLots[3];  // signed dynamic lots per leg
double                  g_vEntry[3];
double                  g_vPeak[3];
bool                    g_vPeakReady[3];
double                  g_vStop[3];
int                     g_vLastDay[3];
int                     g_legSignal[3];
double                  g_lastServerSl   = 0.0;

//+------------------------------------------------------------------+
//| Persistence & naming                                             |
//+------------------------------------------------------------------+
ulong LegMagic(const int leg)
{
   // Virtual legs share broker Magic; reserve a separate state identity per leg.
   return InpMagicNumber + (ulong)leg;
}

// One complete snapshot is committed by switching banks after the data is flushed.
datetime g_lastProcessedBar[3];
datetime g_pendingExit[3];
bool     g_stateDirty = false;
bool     g_recovery = true;
bool     g_suppressEntries = true;
bool     g_recoveryWarning = false;
int      g_liveBrokerOffset = 0;
bool     g_haveLiveBrokerOffset = false;
const int STATE_FIELDS_PER_LEG = 16;

ulong StateHash(const string value)
{
   ulong hash = 1469598103934665603;
   for(int i = 0; i < StringLen(value); i++)
   {
      hash ^= (ulong)StringGetCharacter(value, i);
      hash *= 1099511628211;
   }
   return hash;
}

string GvKey(const int leg, const string field)
{
   string scope = "Net|" + AccountInfoString(ACCOUNT_SERVER) + "|" + _Symbol;
   // At most 60 characters: prefix and separators, signed login, two 16-digit hex fields, suffix.
   return StringFormat("AL%I64d.%016I64X.%016I64X.%s",
                       AccountInfoInteger(ACCOUNT_LOGIN),
                       StateHash(scope), LegMagic(leg), field);
}

string StateCellKey(const int bank, const int index)
{
   return GvKey(index / STATE_FIELDS_PER_LEG,
                StringFormat("%d%02d", bank, index % STATE_FIELDS_PER_LEG));
}

bool SaveStateRecord(double &values[])
{
   if(MQLInfoInteger(MQL_TESTER)) return true;
   string commit = GvKey(0, "V3");
   int bank = (GlobalVariableGet(commit) == 1.0) ? 2 : 1;
   for(int i = 0; i < ArraySize(values); i++)
   {
      if(GlobalVariableSet(StateCellKey(bank, i), values[i]) == 0)
      {
         Print("AuLab: failed to persist state; new entries blocked");
         return false;
      }
   }
   GlobalVariablesFlush();
   if(GlobalVariableSet(commit, (double)bank) == 0)
   {
      Print("AuLab: failed to commit state; new entries blocked");
      return false;
   }
   GlobalVariablesFlush();
   return true;
}

bool     g_ownsInstanceLock = false;
double   g_instanceLockTag  = 0.0;

double ChartLockTag(const long chartId)
{
   return (double)((StateHash(StringFormat("%I64d", chartId)) % 1000000000) + 1);
}

bool IsActiveChartTag(const double tag)
{
   long cid = ChartFirst();
   while(cid >= 0)
   {
      if(MathAbs(ChartLockTag(cid) - tag) < 0.5) return true;
      cid = ChartNext(cid);
   }
   return false;
}

bool AcquireInstanceLock()
{
   if(MQLInfoInteger(MQL_TESTER)) return true;
   string key = GvKey(0, "LK");
   double myTag = ChartLockTag(ChartID());
   if(GlobalVariableCheck(key))
   {
      double holder = GlobalVariableGet(key);
      if(MathAbs(holder - myTag) < 0.5)
      {
         g_ownsInstanceLock = true;
         g_instanceLockTag = myTag;
         return true;
      }
      if(IsActiveChartTag(holder))
      {
         Alert("[AuLab NetPro3] 检测到同终端已有相同 Magic 的实例在运行，拒绝重复挂载以防虚拟账本互相覆盖！");
         return false;
      }
      if(!GlobalVariableSetOnCondition(key, myTag, holder)) return false;
   }
   else
   {
      if(GlobalVariableSet(key, myTag) == 0) return false;
   }
   GlobalVariablesFlush();
   g_ownsInstanceLock = true;
   g_instanceLockTag = myTag;
   return true;
}

void ReleaseInstanceLock()
{
   if(!g_ownsInstanceLock || MQLInfoInteger(MQL_TESTER)) return;
   string key = GvKey(0, "LK");
   if(GlobalVariableCheck(key) && MathAbs(GlobalVariableGet(key) - g_instanceLockTag) < 0.5)
   {
      GlobalVariableDel(key);
      GlobalVariablesFlush();
   }
   g_ownsInstanceLock = false;
}

bool LoadStateRecord(double &values[])
{
   if(MQLInfoInteger(MQL_TESTER)) return false;
   int bank = (int)GlobalVariableGet(GvKey(0, "V3"));
   if(bank != 1 && bank != 2) return false;
   for(int i = 0; i < ArraySize(values); i++)
   {
      if(!GlobalVariableGet(StateCellKey(bank, i), values[i])) return false;
   }
   return true;
}

ulong    g_nextProtectionAttempt = 0;
ulong    g_nextExitAttempt = 0;
datetime g_exitSentAt = 0;
bool     g_exitTargetReady = false;
double   g_exitTarget = 0.0;
ulong    g_realIdentifier = 0;
double   g_lastActual = 0.0;
bool     g_unmappedPosition = false;
bool     g_foreignPosition = false;

int      g_entryLeg = -1;
datetime g_entryBar = 0;
datetime g_entrySentAt = 0;
double   g_entryBefore = 0.0;
double   g_entryLots = 0.0;
double   g_entryPrice = 0.0;
double   g_entryStop = 0.0;

string HudPrefix()
{
   return StringFormat("AuLabNetPro3_%I64u_", InpMagicNumber);
}

bool SaveVirtualState()
{
   double state[48];
   ArrayInitialize(state, 0.0);
   for(int leg = 0; leg < 3; leg++)
   {
      int base = leg * STATE_FIELDS_PER_LEG;
      state[base] = (double)g_lastProcessedBar[leg];
      state[base + 1] = (double)g_pendingExit[leg];
      state[base + 2] = (double)g_vPos[leg];
      state[base + 3] = g_vLots[leg];
      state[base + 4] = g_vEntry[leg];
      state[base + 5] = g_vPeak[leg];
      state[base + 6] = g_vPeakReady[leg] ? 1.0 : 0.0;
      state[base + 7] = g_vStop[leg];
      state[base + 8] = (double)g_vLastDay[leg];
   }
   state[9] = (double)g_entryLeg;
   state[10] = (double)g_entryBar;
   state[11] = (double)g_entrySentAt;
   state[12] = g_entryBefore;
   state[13] = g_entryLots;
   state[14] = g_entryPrice;
   state[15] = g_entryStop;
   state[25] = (double)(g_realIdentifier >> 32);
   state[26] = (double)(uint)g_realIdentifier;
   state[27] = g_lastActual;
   state[28] = g_exitTargetReady ? 1.0 : 0.0;
   state[29] = g_exitTarget;
   state[30] = (double)g_exitSentAt;
   g_stateDirty = !SaveStateRecord(state);
   return !g_stateDirty;
}

void LoadVirtualState()
{
   double state[48];
   if(!LoadStateRecord(state)) return;
   for(int leg = 0; leg < 3; leg++)
   {
      int base = leg * STATE_FIELDS_PER_LEG;
      g_lastProcessedBar[leg] = (datetime)state[base];
      g_pendingExit[leg] = (datetime)state[base + 1];
      g_vPos[leg] = (int)state[base + 2];
      g_vLots[leg] = state[base + 3];
      g_vEntry[leg] = state[base + 4];
      g_vPeak[leg] = state[base + 5];
      g_vPeakReady[leg] = state[base + 6] > 0.5;
      g_vStop[leg] = state[base + 7];
      g_vLastDay[leg] = (int)state[base + 8];
   }
   g_entryLeg = (int)state[9];
   g_entryBar = (datetime)state[10];
   g_entrySentAt = (datetime)state[11];
   g_entryBefore = state[12];
   g_entryLots = state[13];
   g_entryPrice = state[14];
   g_entryStop = state[15];
   g_realIdentifier = ((ulong)state[25] << 32) | (ulong)state[26];
   g_lastActual = state[27];
   g_exitTargetReady = state[28] > 0.5;
   g_exitTarget = state[29];
   g_exitSentAt = (datetime)state[30];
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

bool IsEuDstUtc(const datetime utcTs)
{
   MqlDateTime dt;
   TimeToStruct(utcTs, dt);
   if(dt.mon < 3 || dt.mon > 10) return false;
   if(dt.mon > 3 && dt.mon < 10) return true;
   // Both transition months have 31 days. EU clocks change at 01:00 UTC.
   int lastSunday = 31 - ((dt.day_of_week + 31 - dt.day) % 7);
   bool pastTransition = dt.day > lastSunday || (dt.day == lastSunday && dt.hour >= 1);
   return (dt.mon == 3) ? pastTransition : !pastTransition;
}

void RefreshLiveBrokerOffset()
{
   if(!InpAutoBrokerUtcOffset || MQLInfoInteger(MQL_TESTER) ||
      !TerminalInfoInteger(TERMINAL_CONNECTED)) return;
   g_liveBrokerOffset = (int)MathMax(-12, MathMin(14,
       MathRound((double)(TimeCurrent() - TimeGMT()) / 3600.0)));
   g_haveLiveBrokerOffset = true;
}

datetime ServerToNyTime(const datetime serverTs, const bool live = false)
{
   int offset = InpBrokerUtcOffsetHours;
   if(InpAutoBrokerUtcOffset && live && g_haveLiveBrokerOffset)
      offset = g_liveBrokerOffset;
   else if(InpAutoBrokerUtcOffset && InpBrokerDstMode != 0)
   {
      // At the repeated fall-back hour prefer standard time. XAU normally has no Sunday bars here.
      datetime winterUtc = serverTs - offset * 3600;
      bool winterIsSummer = (InpBrokerDstMode == 1) ? IsEuDstUtc(winterUtc) : IsUsDstUtc(winterUtc);
      datetime summerUtc = winterUtc - 3600;
      bool summerIsSummer = (InpBrokerDstMode == 1) ? IsEuDstUtc(summerUtc) : IsUsDstUtc(summerUtc);
      if(winterIsSummer && summerIsSummer) offset++;
   }
   datetime utcTs = serverTs - offset * 3600;
   return utcTs + (IsUsDstUtc(utcTs) ? -4 : -5) * 3600;
}

void XauTradingClock(const datetime serverBarTime, MqlDateTime &day)
{
   datetime shifted = ServerToNyTime(serverBarTime) + 7 * 3600;
   TimeToStruct(shifted, day);
   if(day.day_of_week == 6) TimeToStruct(shifted + 2 * 86400, day);
   else if(day.day_of_week == 0) TimeToStruct(shifted + 86400, day);
}

int XauTradingDayKey(const datetime serverBarTime)
{
   MqlDateTime dt;
   XauTradingClock(serverBarTime, dt);
   return dt.year * 10000 + dt.mon * 100 + dt.day;
}

long Xau8hBucketId(const datetime serverBarTime)
{
   MqlDateTime dt;
   XauTradingClock(serverBarTime, dt);
   long dayKey = (long)dt.year * 10000 + dt.mon * 100 + dt.day;
   return dayKey * 10 + dt.hour / 8;
}

bool IsMacroEntryBlocked(const datetime serverBarTime, string &reasonOut)
{
   reasonOut = "绿灯常规";
   datetime nyTs = ServerToNyTime(serverBarTime, true);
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
   double tick = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double lossValue = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE_LOSS);
   if(tick <= 0.0) return 0.0;
   if(lossValue > 0.0) return lossValue / tick;

   double lots = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double price = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   if(lots <= 0.0 || price <= tick) return 0.0;
   double buyLoss, sellLoss;
   if(!OrderCalcProfit(ORDER_TYPE_BUY, _Symbol, lots, price, price - tick, buyLoss) ||
      !OrderCalcProfit(ORDER_TYPE_SELL, _Symbol, lots, price, price + tick, sellLoss)) return 0.0;
   return MathMax(MathAbs(buyLoss), MathAbs(sellLoss)) / (lots * tick);
}

int VolumeDigits(const double step)
{
   for(int digits = 0; digits < 8; digits++)
      if(MathAbs(NormalizeDouble(step, digits) - step) < 1e-12) return digits;
   return 8;
}

double FloorLots(const double raw, const double vmin, const double vstep)
{
   // Tolerate binary representation error at an exact grid boundary.
   double steps = MathFloor((raw - vmin) / vstep + 1e-9);
   int digits = MathMax(VolumeDigits(vmin), VolumeDigits(vstep));
   return NormalizeDouble(vmin + steps * vstep, digits);
}

double QuantizePositiveLots(const double rawLots, const double capLots, const bool allowUpscale = true)
{
   double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double vstep = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   double cap = MathMin(vmax, capLots);
   if(vmin <= 0.0 || vstep <= 0.0 || cap + 1e-9 < vmin || rawLots <= 0.0) return 0.0;
   if(rawLots + 1e-9 < vmin)
   {
      if(!allowUpscale) return 0.0;
      if(!InpAllowMinLotUpscale || vmin / rawLots > InpMaxUpscaleRatio)
      {
         PrintFormat("AuLab: entry skipped, minimum %.8f lots exceeds allowed risk for %.8f lots", vmin, rawLots);
         return 0.0;
      }
      return vmin;
   }
   return FloorLots(MathMax(vmin, MathMin(rawLots, cap)), vmin, vstep);
}

int OrderSide(const ENUM_ORDER_TYPE type)
{
   switch(type)
   {
      case ORDER_TYPE_BUY:
      case ORDER_TYPE_BUY_LIMIT:
      case ORDER_TYPE_BUY_STOP:
      case ORDER_TYPE_BUY_STOP_LIMIT: return 1;
      case ORDER_TYPE_SELL:
      case ORDER_TYPE_SELL_LIMIT:
      case ORDER_TYPE_SELL_STOP:
      case ORDER_TYPE_SELL_STOP_LIMIT: return -1;
   }
   return 0;
}

bool EntryOrderCheck(MqlTradeRequest &req, const double eaGrossAfter, const double symbolGrossAfter,
                     const double directionalAfter)
{
   double directionLots = directionalAfter;
   int side = OrderSide(req.type);
   for(int i = OrdersTotal() - 1; i >= 0; i--)
   {
      if(OrderGetTicket(i) == 0 || OrderGetString(ORDER_SYMBOL) != _Symbol) continue;
      if(OrderSide((ENUM_ORDER_TYPE)OrderGetInteger(ORDER_TYPE)) == side)
         directionLots += OrderGetDouble(ORDER_VOLUME_CURRENT);
   }

   double limit = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_LIMIT);
   if(eaGrossAfter > InpMaxTotalLots + 1e-9 || symbolGrossAfter > InpMaxTotalLots + 1e-9 ||
      (limit > 0.0 && directionLots > limit + 1e-9))
   {
      Print("AuLab: entry skipped, EA or symbol volume limit reached");
      return false;
   }

   MqlTradeCheckResult check = {};
   if(!OrderCheck(req, check) || (check.retcode != 0 && check.retcode != TRADE_RETCODE_DONE) ||
      check.margin_free <= AccountInfoDouble(ACCOUNT_EQUITY) * InpMinFreeMarginPct / 100.0)
   {
      PrintFormat("AuLab: entry OrderCheck blocked ret=%u free=%.2f (%s)",
                  check.retcode, check.margin_free, check.comment);
      return false;
   }
   return true;
}

bool ConfirmedDeal()
{
   uint retcode = g_trade.ResultRetcode();
   return (retcode == TRADE_RETCODE_DONE || retcode == TRADE_RETCODE_DONE_PARTIAL) &&
          g_trade.ResultVolume() > 0.0;
}

bool UncertainExecution(const uint retcode)
{
   return retcode == TRADE_RETCODE_TIMEOUT || retcode == TRADE_RETCODE_CONNECTION ||
          retcode == TRADE_RETCODE_PLACED;
}

void MarketRequest(MqlTradeRequest &req, const int side, const double volume,
                   const ulong magic, const double sl, const string comment)
{
   ZeroMemory(req);
   req.action = TRADE_ACTION_DEAL;
   req.symbol = _Symbol;
   req.magic = magic;
   req.type = (side > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   req.volume = volume;
   req.price = SymbolInfoDouble(_Symbol, side > 0 ? SYMBOL_ASK : SYMBOL_BID);
   req.sl = sl;
   req.deviation = InpSlippagePoints;
   req.type_filling = g_fillingMode;
   req.comment = comment;
}

ulong ExecutionClock()
{
   return MQLInfoInteger(MQL_TESTER) ? (ulong)TimeCurrent() * 1000 : GetTickCount64();
}

bool TradeSessionOpen()
{
   if(!MQLInfoInteger(MQL_TESTER) && !TerminalInfoInteger(TERMINAL_CONNECTED)) return false;
   MqlDateTime now;
   TimeToStruct(TimeCurrent(), now);
   int seconds = now.hour * 3600 + now.min * 60 + now.sec;
   // Session times are seconds from midnight and may cross midnight.
   bool listed = false;
   datetime from, to;
   for(int previous = 0; previous <= 1; previous++)
   {
      ENUM_DAY_OF_WEEK day = (ENUM_DAY_OF_WEEK)((now.day_of_week + 7 - previous) % 7);
      for(uint session = 0; SymbolInfoSessionTrade(_Symbol, day, session, from, to); session++)
      {
         if(previous == 0) listed = true;
         int start = (int)from;
         int end = (int)to;
         if(end <= start) end += 86400;
         int elapsed = seconds + previous * 86400;
         if(elapsed >= start && elapsed < end) return true;
      }
   }
   // Some symbols expose no session table. Let the server decide on a live tick.
   if(!listed)
   {
      for(int day = 0; day < 7; day++)
         if(SymbolInfoSessionTrade(_Symbol, (ENUM_DAY_OF_WEEK)day, 0, from, to)) return false;
      return true;
   }
   return false;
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
bool ComputeAllIndicatorsAndSignals(const int shift)
{
   // Fetch 750 closed H1 bars (~32 trading days -> ~95 sealed 8H bars, plenty for 8H ATR20 + IAR30)
   const int NEED = 750;
   MqlRates rates[];
   ArraySetAsSeries(rates, false); // chronological: 0 = oldest, count-1 = latest CLOSED H1 bar
   int copied = CopyRates(_Symbol, PERIOD_H1, shift, NEED, rates);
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
   datetime liveBarTime = iTime(_Symbol, PERIOD_H1, shift - 1);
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
         if(sealedNow && latestSealedId == curB)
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
//| Netting Position Sync + Server-Side Catastrophe Hard SL          |
//+------------------------------------------------------------------+
const string NET_ORDER_TAG = "AuLab_NetPro3_Sync";
const string NET_ENTRY_TAG = "AuLabN:";

bool ManagedOrderComment(const string comment)
{
   return StringFind(comment, NET_ORDER_TAG) == 0 || StringFind(comment, NET_ENTRY_TAG) == 0;
}

string BrokerDealComment(const ulong deal)
{
   string comment = HistoryDealGetString(deal, DEAL_COMMENT);
   if(ManagedOrderComment(comment)) return comment;
   ulong order = (ulong)HistoryDealGetInteger(deal, DEAL_ORDER);
   return HistoryOrderGetString(order, ORDER_COMMENT);
}

bool ManagedPosition(const ulong identifier)
{
   if(InpAllowTakeoverManual) return true;
   if(!HistorySelectByPosition(identifier)) return false;
   bool hasOpen = false;
   for(int i = 0; i < HistoryDealsTotal(); i++)
   {
      ulong deal = HistoryDealGetTicket(i);
      if(deal == 0) return false;
      ENUM_DEAL_TYPE type = (ENUM_DEAL_TYPE)HistoryDealGetInteger(deal, DEAL_TYPE);
      if(type != DEAL_TYPE_BUY && type != DEAL_TYPE_SELL) continue;
      ENUM_DEAL_REASON reason = (ENUM_DEAL_REASON)HistoryDealGetInteger(deal, DEAL_REASON);
      if(reason == DEAL_REASON_SL || reason == DEAL_REASON_TP || reason == DEAL_REASON_SO) continue;
      if(reason != DEAL_REASON_EXPERT || (ulong)HistoryDealGetInteger(deal, DEAL_MAGIC) != InpMagicNumber ||
         !ManagedOrderComment(BrokerDealComment(deal))) return false;
      if(HistoryDealGetInteger(deal, DEAL_ENTRY) == DEAL_ENTRY_IN ||
         HistoryDealGetInteger(deal, DEAL_ENTRY) == DEAL_ENTRY_INOUT) hasOpen = true;
   }
   return hasOpen;
}

bool SelectManagedPosition()
{
   if(!PositionSelect(_Symbol)) return false;
   ulong identifier = (ulong)PositionGetInteger(POSITION_IDENTIFIER);
   if(!ManagedPosition(identifier)) return false;
   // Refresh after the history read so subsequent code never acts on cached position volume.
   return PositionSelect(_Symbol) && (ulong)PositionGetInteger(POSITION_IDENTIFIER) == identifier;
}

double SelectedNetLots()
{
   return (PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? 1.0 : -1.0) *
          PositionGetDouble(POSITION_VOLUME);
}

double GetActualNetLots(double &avgPxOut, double &floatPnlOut, double &curSlOut)
{
   avgPxOut = 0.0; floatPnlOut = 0.0; curSlOut = 0.0;
   if(!SelectManagedPosition()) return 0.0;
   avgPxOut = PositionGetDouble(POSITION_PRICE_OPEN);
   floatPnlOut = PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
   curSlOut = PositionGetDouble(POSITION_SL);
   return SelectedNetLots();
}

double ActualNetLots()
{
   return SelectManagedPosition() ? SelectedNetLots() : 0.0;
}

double ComputeTargetNetLots()
{
   double net = 0.0;
   for(int leg = 0; leg < 3; leg++)
      if(g_pendingExit[leg] == 0) net += g_vLots[leg];
   return MathMax(-InpMaxNetLots, MathMin(InpMaxNetLots, net));
}

bool HasManagedOrder()
{
   for(int i = OrdersTotal() - 1; i >= 0; i--)
      if(OrderGetTicket(i) != 0 && OrderGetString(ORDER_SYMBOL) == _Symbol &&
         (ulong)OrderGetInteger(ORDER_MAGIC) == InpMagicNumber &&
         ManagedOrderComment(OrderGetString(ORDER_COMMENT))) return true;
   return false;
}

bool HasPendingExit()
{
   for(int leg = 0; leg < 3; leg++)
      if(g_pendingExit[leg] != 0) return true;
   return false;
}

bool DisasterSlEnabled()
{
   return InpCatastropheSlAtr > 0.0 || InpMaxLossUsd > 0.0;
}

double ComputeCatastropheSlPrice(const int side, const double reference, const double lots,
                                 const bool strict)
{
   double dist = InpCatastropheSlAtr * g_atr14;
   double perPrice = PriceValuePerLot();
   if(strict && InpMaxLossUsd > 0.0 && perPrice <= 0.0) return 0.0;
   if(InpMaxLossUsd > 0.0 && perPrice > 0.0)
   {
      double cashDist = InpMaxLossUsd / (lots * perPrice);
      dist = (dist > 0.0) ? MathMin(dist, cashDist) : cashDist;
   }
   if(dist <= 0.0) return 0.0;

   double point = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   double tick = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   if(point <= 0.0 || tick <= 0.0) return 0.0;
   double stopDist = MathMax(point, SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * point);
   double quote = SymbolInfoDouble(_Symbol, side > 0 ? SYMBOL_BID : SYMBOL_ASK);
   if(quote <= 0.0) return 0.0;
   double sl = reference - side * dist;
   double limit = quote - side * stopDist;
   if(strict)
   {
      sl = (side > 0 ? MathCeil(sl / tick) : MathFloor(sl / tick)) * tick;
      if(side * (sl - limit) > point * 1e-6) return 0.0;
   }
   else
   {
      sl = side > 0 ? MathMin(sl, limit) : MathMax(sl, limit);
      sl = (side > 0 ? MathFloor(sl / tick) : MathCeil(sl / tick)) * tick;
   }
   return NormalizeDouble(sl, _Digits);
}

bool MaintainProtection(const bool repair, const bool tighten = false)
{
   if(!DisasterSlEnabled()) return true;
   if(!SelectManagedPosition()) return !PositionSelect(_Symbol);
   double currentSl = PositionGetDouble(POSITION_SL);
   g_lastServerSl = currentSl;
   if(!repair || (currentSl > 0.0 && !tighten) || !TradeSessionOpen() || g_atr14 <= 0.0)
      return currentSl > 0.0;

   ulong ticket = (ulong)PositionGetInteger(POSITION_TICKET);
   double actual = SelectedNetLots();
   double sl = ComputeCatastropheSlPrice(actual > 0.0 ? 1 : -1,
                                        PositionGetDouble(POSITION_PRICE_OPEN), MathAbs(actual), false);
   if(sl <= 0.0) return currentSl > 0.0;
   if(currentSl > 0.0 && (actual > 0.0 ? sl - currentSl : currentSl - sl) < 10.0 * _Point)
      return true;
   g_trade.PositionModify(ticket, sl, PositionGetDouble(POSITION_TP));
   uint retcode = g_trade.ResultRetcode();
   if(!PositionSelectByTicket(ticket)) return !PositionSelect(_Symbol);
   g_lastServerSl = PositionGetDouble(POSITION_SL);
   bool modOk = (retcode == TRADE_RETCODE_DONE || retcode == TRADE_RETCODE_NO_CHANGES);
   if(tighten && (!modOk || (actual > 0.0 ? g_lastServerSl + 10.0 * _Point < sl : g_lastServerSl - 10.0 * _Point > sl)))
   {
      PrintFormat("AuLab: disaster SL tighten failed ticket=%I64u old=%.5f target=%.5f live=%.5f ret=%u",
                  ticket, currentSl, sl, g_lastServerSl, retcode);
      return false;
   }
   if(g_lastServerSl > 0.0 && (modOk || currentSl > 0.0)) return true;
   PrintFormat("AuLab: disaster SL repair unconfirmed ticket=%I64u ret=%u", ticket, retcode);
   return false;
}

void RememberActual()
{
   g_lastActual = 0.0;
   g_realIdentifier = 0;
   if(!SelectManagedPosition()) return;
   g_lastActual = SelectedNetLots();
   g_realIdentifier = (ulong)PositionGetInteger(POSITION_IDENTIFIER);
}

void ClearVirtualExposure()
{
   for(int leg = 0; leg < 3; leg++)
   {
      ClearLeg(leg);
      g_pendingExit[leg] = 0;
   }
   g_exitTargetReady = false;
   g_exitSentAt = 0;
}

string EntryComment()
{
   return StringFormat("%s%d:%I64d", NET_ENTRY_TAG, g_entryLeg, (long)g_entryBar);
}

void CommitNetEntry(const double actual)
{
   double delta = actual - g_entryBefore;
   if(delta * g_entryLots <= 0.0) return;

   int leg = g_entryLeg;
   int side = g_entryLots > 0.0 ? 1 : -1;
   g_vPos[leg] = side;
   g_vLots[leg] = side * MathMin(MathAbs(delta), MathAbs(g_entryLots));
   g_vEntry[leg] = g_entryPrice;
   g_vStop[leg] = g_entryStop;
   g_vPeak[leg] = g_entryPrice;
   g_vPeakReady[leg] = false;
   if(actual * side > 0.0 && MathAbs(actual) > MathAbs(g_entryBefore))
      g_vLastDay[leg] = XauTradingDayKey(g_entryBar);
   g_entryLeg = -1;
   RememberActual();
   SaveVirtualState();
}

bool EntryDealInHistory()
{
   if(!HistorySelect(g_entrySentAt, TimeCurrent())) return false;
   string tag = EntryComment();
   for(int i = HistoryDealsTotal() - 1; i >= 0; i--)
   {
      ulong deal = HistoryDealGetTicket(i);
      if(deal != 0 && HistoryDealGetString(deal, DEAL_SYMBOL) == _Symbol &&
         (ulong)HistoryDealGetInteger(deal, DEAL_MAGIC) == InpMagicNumber &&
         StringFind(BrokerDealComment(deal), tag) == 0 && HistoryDealGetDouble(deal, DEAL_VOLUME) > 0.0)
         return true;
   }
   return false;
}

void ReconcileNettingBook()
{
   if(!MQLInfoInteger(MQL_TESTER) && !TerminalInfoInteger(TERMINAL_CONNECTED)) return;
   bool havePosition = PositionSelect(_Symbol);
   bool managed = havePosition && SelectManagedPosition();
   if(havePosition && !managed)
   {
      if(!g_foreignPosition) Print("AuLab: external or unverifiable net position; trading and SL changes suspended");
      g_foreignPosition = true;
      return;
   }
   g_foreignPosition = false;
   double actual = managed ? SelectedNetLots() : 0.0;
   ulong identifier = managed ? (ulong)PositionGetInteger(POSITION_IDENTIFIER) : 0;

   if(g_entryLeg >= 0 && !HasManagedOrder())
   {
      bool confirmed = EntryDealInHistory();
      if(confirmed && (actual - g_entryBefore) * g_entryLots > 0.0)
      {
         CommitNetEntry(actual);
         return;
      }
      if(TimeCurrent() - g_entrySentAt > 30 && HistorySelect(g_entrySentAt, TimeCurrent()))
      {
         g_entryLeg = -1;
         SaveVirtualState();
      }
   }
   if(g_entryLeg >= 0) return;

   bool isUnmapped = managed && g_realIdentifier == 0;
   if(isUnmapped && InpAllowTakeoverManual && !HasPendingExit())
   {
      datetime bar = iTime(_Symbol, PERIOD_H1, 1);
      if(bar > 0)
      {
         g_unmappedPosition = false;
         RememberActual();
         ArmPendingExit(0, bar, "explicit_manual_takeover");
         SaveVirtualState();
         return;
      }
   }
   if(isUnmapped && !g_unmappedPosition)
      Print("AuLab: owned net position has no trusted virtual book; protecting SL and blocking entries");
   g_unmappedPosition = isUnmapped;

   // A different identifier or an unexplained flat position can be an offline SL or external fill.
   bool replaced = identifier != 0 && identifier != g_realIdentifier;
   bool unexpectedlyFlat = identifier == 0 && !g_exitTargetReady;
   if(g_realIdentifier != 0 && (replaced || unexpectedlyFlat))
   {
      ClearVirtualExposure();
      g_lastActual = 0.0;
      g_realIdentifier = 0;
      g_unmappedPosition = managed;
      SaveVirtualState();
   }
   else if(managed && !g_exitTargetReady && MathAbs(actual - g_lastActual) > 1e-9 && !g_unmappedPosition)
   {
      // An unallocated fill changed exposure. Keep the existing protection and wait for a flat book.
      ClearVirtualExposure();
      g_lastActual = 0.0;
      g_realIdentifier = 0;
      g_unmappedPosition = true;
      SaveVirtualState();
   }
   else if(managed && !g_exitTargetReady && !g_unmappedPosition && g_realIdentifier != 0)
   {
      double vsum = g_vLots[0] + g_vLots[1] + g_vLots[2];
      if(MathAbs(vsum - actual) > 1e-6)
      {
         PrintFormat("AuLab: virtual book drift detected vsum=%.6f actual=%.6f; freezing entries and keeping SL",
                     vsum, actual);
         g_unmappedPosition = true;
         SaveVirtualState();
      }
   }
}

void ConserveVirtualBook(const double actual)
{
   double vsum = g_vLots[0] + g_vLots[1] + g_vLots[2];
   if(MathAbs(vsum - actual) <= 1e-6) return;
   if(MathAbs(actual) <= 1e-9)
   {
      ClearVirtualExposure();
      return;
   }
   // When a reduce-only cap leaves surviving virtual lots larger than actual net exposure,
   // deterministically trim surviving same-side legs so sum(g_vLots) == actual.
   if(vsum * actual > 0.0 && MathAbs(vsum) > MathAbs(actual))
   {
      double excess = MathAbs(vsum) - MathAbs(actual);
      int actualSign = (actual > 0.0) ? 1 : -1;
      for(int leg = 2; leg >= 0 && excess > 1e-9; leg--)
      {
         if(g_vPos[leg] != actualSign || MathAbs(g_vLots[leg]) <= 1e-9) continue;
         double legAbs = MathAbs(g_vLots[leg]);
         double trim = MathMin(legAbs, excess);
         double rem = legAbs - trim;
         excess -= trim;
         if(rem <= 1e-9) ClearLeg(leg);
         else g_vLots[leg] = actualSign * rem;
      }
      double postSum = g_vLots[0] + g_vLots[1] + g_vLots[2];
      if(MathAbs(postSum - actual) <= 1e-6)
      {
         PrintFormat("AuLab: virtual book conserved to actual=%.6f after reduce-only exit", actual);
         return;
      }
   }
   PrintFormat("AuLab: virtual book conservation fallback vsum=%.6f actual=%.6f; freezing entries", vsum, actual);
   g_unmappedPosition = true;
}

double ExitTarget(const double actual, const double desired)
{
   double capped = actual * desired > 0.0 ? MathMin(MathAbs(actual), MathAbs(desired)) : 0.0;
   return (actual >= 0.0 ? 1.0 : -1.0) * QuantizePositiveLots(capped, InpMaxNetLots, false);
}

void ArmPendingExit(const int leg, const datetime bar, const string reason)
{
   if(g_pendingExit[leg] != 0) return;
   g_pendingExit[leg] = bar;
   if(g_exitTargetReady) g_exitTarget = ExitTarget(g_exitTarget, g_exitTarget - g_vLots[leg]);
   PrintFormat("AuLab: net exit armed leg=%d bar=%s reason=%s", leg + 1, TimeToString(bar), reason);
}

bool FinishNetExit(const double actual)
{
   if(!g_exitTargetReady || HasManagedOrder() || actual * g_exitTarget < 0.0 ||
      MathAbs(actual) > MathAbs(g_exitTarget) + 1e-9) return false;
   if(actual == 0.0 && g_exitTarget != 0.0)
      ClearVirtualExposure();
   else
   {
      for(int leg = 0; leg < 3; leg++)
      {
         if(g_pendingExit[leg] != 0) ClearLeg(leg);
         g_pendingExit[leg] = 0;
      }
      g_exitTargetReady = false;
      g_exitSentAt = 0;
      ConserveVirtualBook(actual);
   }
   RememberActual();
   SaveVirtualState();
   return true;
}

void RetryPendingExits()
{
   if(!HasPendingExit() || g_foreignPosition || g_unmappedPosition || g_entryLeg >= 0 ||
      HasManagedOrder() || ExecutionClock() < g_nextExitAttempt ||
      (!MQLInfoInteger(MQL_TESTER) && !TerminalInfoInteger(TERMINAL_CONNECTED))) return;
   bool managed = SelectManagedPosition();
   if(!managed && PositionSelect(_Symbol)) return;
   double actual = managed ? SelectedNetLots() : 0.0;
   if(!g_exitTargetReady)
   {
      double exiting = 0.0;
      bool mapped = false;
      for(int leg = 0; leg < 3; leg++)
      {
         if(g_pendingExit[leg] != 0) exiting += g_vLots[leg];
         if(g_vPos[leg] != 0) mapped = true;
      }
      // Removing an offsetting leg may only reduce existing broker exposure.
      g_exitTarget = ExitTarget(actual, mapped ? actual - exiting : 0.0);
      g_exitTargetReady = true;
      if(!SaveVirtualState()) return;
   }
   if(FinishNetExit(actual)) return;
   if(g_exitTarget * actual < 0.0) return;
   if(!TradeSessionOpen() || (g_exitSentAt != 0 && TimeCurrent() - g_exitSentAt < 30)) return;

   double reduction = MathAbs(actual) - MathAbs(g_exitTarget);
   double lots = QuantizePositiveLots(reduction, MathAbs(actual), false);
   if(lots <= 0.0)
      lots = QuantizePositiveLots(MathAbs(actual), MathAbs(actual), false);
   if(lots <= 0.0) return;
   MqlTradeRequest req;
   MqlTradeResult result = {};
   MarketRequest(req, actual > 0.0 ? -1 : 1, lots, InpMagicNumber, 0.0, NET_ORDER_TAG);
   req.position = (ulong)PositionGetInteger(POSITION_TICKET);
   g_exitSentAt = TimeCurrent();
   if(!SaveVirtualState())
   {
      g_exitSentAt = 0;
      return;
   }

   g_nextExitAttempt = ExecutionClock() + 5000;
   bool sent = OrderSend(req, result);
   bool filled = sent && (result.retcode == TRADE_RETCODE_DONE ||
                         result.retcode == TRADE_RETCODE_DONE_PARTIAL) && result.volume > 0.0;
   bool stillManaged = SelectManagedPosition();
   if(!stillManaged && PositionSelect(_Symbol)) return;
   double remaining = stillManaged ? SelectedNetLots() : 0.0;
   if((filled && MathAbs(remaining) + 1e-9 < MathAbs(actual)) ||
      (!filled && !UncertainExecution(result.retcode))) g_exitSentAt = 0;
   PrintFormat("AuLab: net exit ticket=%I64u ret=%u confirmed=%d actual=%.8f remaining=%.8f target=%.8f",
               req.position, result.retcode, (int)filled, actual, remaining, g_exitTarget);
   if(!FinishNetExit(remaining)) SaveVirtualState();
}

bool SubmitNetEntry(const int leg, const int side, const double requested, const double stop,
                    const datetime bar, const double closePx)
{
   if(requested <= 0.0 || g_entryLeg >= 0 || HasPendingExit() || HasManagedOrder() ||
      g_foreignPosition || g_unmappedPosition || g_stateDirty || !TradeSessionOpen()) return false;
   bool managed = SelectManagedPosition();
   if(!managed && PositionSelect(_Symbol)) return false;
   double actual = managed ? SelectedNetLots() : 0.0;
   ulong ticket = managed ? (ulong)PositionGetInteger(POSITION_TICKET) : 0;
   double currentPrice = managed ? PositionGetDouble(POSITION_PRICE_OPEN) : 0.0;
   double currentSl = managed ? PositionGetDouble(POSITION_SL) : 0.0;
   bool reducing = actual * side < 0.0;
   double capacity = reducing ? MathAbs(actual) : InpMaxNetLots - MathAbs(actual);
   double lots = QuantizePositiveLots(requested, capacity, false);
   if(lots <= 0.0) return false;
   double postTrade = actual + side * lots;

   if(!reducing && InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
      return false;
   double sl = 0.0;
   double price = SymbolInfoDouble(_Symbol, side > 0 ? SYMBOL_ASK : SYMBOL_BID);
   if(!reducing && DisasterSlEnabled())
   {
      double ref = (currentPrice * MathAbs(actual) + lots * price) / MathAbs(postTrade);
      sl = ComputeCatastropheSlPrice(side, ref, MathAbs(postTrade), true);
      if(sl <= 0.0) return false;
      if(currentSl > 0.0) sl = side > 0 ? MathMax(sl, currentSl) : MathMin(sl, currentSl);
   }
   double gross = lots;
   for(int i = 0; i < 3; i++) gross += MathAbs(g_vLots[i]);

   g_entryLeg = leg;
   g_entryBar = bar;
   g_entrySentAt = TimeCurrent();
   g_entryBefore = actual;
   g_entryLots = side * lots;
   g_entryPrice = closePx;
   g_entryStop = stop;
   MqlTradeRequest req;
   MarketRequest(req, side, lots, InpMagicNumber, sl, EntryComment());
   req.price = price;
   if(reducing) req.position = ticket;
   if(!EntryOrderCheck(req, MathMax(gross, MathAbs(postTrade)), MathAbs(postTrade),
                       MathMax(0.0, side * postTrade)) || !SaveVirtualState())
   {
      g_entryLeg = -1;
      return false;
   }

   uint retcode;
   bool filled;
   if(reducing)
   {
      MqlTradeResult result = {};
      bool sent = OrderSend(req, result);
      retcode = result.retcode;
      filled = sent && (retcode == TRADE_RETCODE_DONE || retcode == TRADE_RETCODE_DONE_PARTIAL) &&
               result.volume > 0.0;
   }
   else
   {
      g_trade.PositionOpen(req.symbol, req.type, req.volume, req.price, req.sl, 0.0, req.comment);
      retcode = g_trade.ResultRetcode();
      filled = ConfirmedDeal();
   }
   double nowActual = ActualNetLots();
   bool reconciled = filled && !HasManagedOrder() && (nowActual - actual) * side > 0.0 &&
                     (nowActual != 0.0 || !PositionSelect(_Symbol));
   if(reconciled) CommitNetEntry(nowActual);
   else if(!filled && !UncertainExecution(retcode))
   {
      g_entryLeg = -1;
      SaveVirtualState();
   }
   PrintFormat("AuLab: net entry leg=%d ret=%u confirmed=%d before=%.8f after=%.8f",
               leg + 1, retcode, (int)reconciled, actual, nowActual);
   return reconciled;
}

void OnTradeTransaction(const MqlTradeTransaction &trans, const MqlTradeRequest &request,
                        const MqlTradeResult &result)
{
   if(!g_initialized || trans.type != TRADE_TRANSACTION_DEAL_ADD || !HistoryDealSelect(trans.deal) ||
      HistoryDealGetString(trans.deal, DEAL_SYMBOL) != _Symbol) return;
   PrintFormat("AuLab: net deal=%I64u position=%I64u volume=%.8f reason=%s",
               trans.deal, trans.position, HistoryDealGetDouble(trans.deal, DEAL_VOLUME),
               EnumToString((ENUM_DEAL_REASON)HistoryDealGetInteger(trans.deal, DEAL_REASON)));
   ENUM_DEAL_REASON reason = (ENUM_DEAL_REASON)HistoryDealGetInteger(trans.deal, DEAL_REASON);
   if((reason == DEAL_REASON_SL || reason == DEAL_REASON_SO) &&
      g_realIdentifier == (ulong)HistoryDealGetInteger(trans.deal, DEAL_POSITION_ID) &&
      !PositionSelect(_Symbol))
   {
      ClearVirtualExposure();
      g_entryLeg = -1;
      RememberActual();
      SaveVirtualState();
   }
   ReconcileNettingBook();
   if(!g_foreignPosition && !g_unmappedPosition) FinishNetExit(ActualNetLots());
   MaintainProtection(true);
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
                  StringFormat("AuLab 3合1动态Netting EA  |  %s · %s  |  %s",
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
                  StringFormat("离线守卫: %s  |  点差:%d/%d  |  倒计时:%s",
                               g_macroStatusTxt, (int)spread, InpMaxSpreadPoints, cd),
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
void EvaluateExits(const int shift, const datetime bar)
{
   // Only the existing virtual book is evaluated during replay.
   if(bar > g_lastProcessedBar[0] && g_vPos[0] != 0 && g_pendingExit[0] == 0)
   {
      g_vStop[0] = g_st1hLine;
      if(!InpEnableLeg1_First2hIb || g_st1hFlip == -g_vPos[0])
         ArmPendingExit(0, bar, "supertrend_1h_or_disabled");
   }

   if(bar > g_lastProcessedBar[1] && g_vPos[1] != 0 && g_pendingExit[1] == 0)
   {
      if(g_st8hLine > 0.0) g_vStop[1] = g_st8hLine;
      if(!InpEnableLeg2_Mtf8hCont || (g_sealed8hNow && g_st8hFlip == -g_vPos[1]))
         ArmPendingExit(1, bar, "supertrend_8h_or_disabled");
   }

   if(bar > g_lastProcessedBar[2] && g_vPos[2] != 0 && g_pendingExit[2] == 0)
   {
      double closePx = iClose(_Symbol, PERIOD_H1, shift);
      if(!g_vPeakReady[2]) { g_vPeak[2] = closePx; g_vPeakReady[2] = true; }
      else g_vPeak[2] = g_vPos[2] > 0 ? MathMax(g_vPeak[2], closePx) : MathMin(g_vPeak[2], closePx);
      double width = 5.0 * g_atr14;
      g_vStop[2] = g_vPeak[2] - g_vPos[2] * width;
      if(!InpEnableLeg3_ContangoTr || g_vPos[2] * (g_vPeak[2] - closePx) >= width)
         ArmPendingExit(2, bar, "chandelier_5atr_or_disabled");
   }
}

void EvaluateEntries(const int shift, const datetime bar)
{
   double closePx = iClose(_Symbol, PERIOD_H1, shift);
   int day = XauTradingDayKey(bar);
   if(InpEnableLeg1_First2hIb && g_vPos[0] == 0 && g_legSignal[0] != 0 && g_vLastDay[0] != day)
   {
      double lots = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, g_convScale);
      SubmitNetEntry(0, g_legSignal[0], lots, g_st1hLine, bar, closePx);
   }
   if(InpEnableLeg2_Mtf8hCont && g_sealed8hNow && g_vPos[1] == 0 && g_legSignal[1] != 0 && g_vLastDay[1] != day)
   {
      double lots = CalcDynamicLegLots(g_atr14_8h, 0.50, g_iarRank8h, 1.0);
      SubmitNetEntry(1, g_legSignal[1], lots, g_st8hLine, bar, closePx);
   }
   if(InpEnableLeg3_ContangoTr && g_vPos[2] == 0 && g_legSignal[2] != 0 && g_vLastDay[2] != day)
   {
      double lots = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, 1.0);
      SubmitNetEntry(2, g_legSignal[2], lots, closePx - g_legSignal[2] * 5.0 * g_atr14, bar, closePx);
   }
}

bool PrepareBarReplay(const datetime latest)
{
   if(g_entryLeg >= 0 || g_foreignPosition) return false;
   for(int leg = 0; leg < 3; leg++)
   {
      if(g_vPos[leg] == 0) g_lastProcessedBar[leg] = latest;
      if(g_lastProcessedBar[leg] <= 0) return false;
   }
   return true;
}

void ReportRecoveryBlocked(const string reason)
{
   if(!g_recoveryWarning) Print("AuLab: ", reason, "; new entries blocked");
   g_recoveryWarning = true;
   g_suppressEntries = true;
}

void ProcessClosedBars()
{
   if(!MQLInfoInteger(MQL_TESTER) && !TerminalInfoInteger(TERMINAL_CONNECTED)) return;
   if(!SeriesInfoInteger(_Symbol, PERIOD_H1, SERIES_SYNCHRONIZED)) return;
   datetime latest = iTime(_Symbol, PERIOD_H1, 1);
   if(latest <= 0) return;
   if(g_recovery && !PrepareBarReplay(latest))
   {
      ReportRecoveryBlocked("H1 recovery data or broker reconciliation unavailable");
      return;
   }

   int oldestShift = 1;
   for(int leg = 0; leg < 3; leg++)
   {
      int cursorShift = iBarShift(_Symbol, PERIOD_H1, g_lastProcessedBar[leg], true);
      if(cursorShift < 1)
      {
         ReportRecoveryBlocked("missing H1 checkpoint history");
         return;
      }
      oldestShift = MathMax(oldestShift, cursorShift - 1);
   }
   datetime currentOpen = iTime(_Symbol, PERIOD_H1, 0);
   bool fresh = currentOpen > 0 && TimeCurrent() >= currentOpen && TimeCurrent() - currentOpen <= 60;
   bool replay = g_recovery || oldestShift > 1 || g_suppressEntries || !fresh;
   if(replay) g_suppressEntries = true;
   int lastShift = MathMax(1, oldestShift - 23);
   for(int shift = oldestShift; shift >= lastShift; shift--)
   {
      datetime bar = iTime(_Symbol, PERIOD_H1, shift);
      bool unprocessed = false;
      for(int leg = 0; leg < 3; leg++)
         if(bar > g_lastProcessedBar[leg]) unprocessed = true;
      if(!unprocessed && g_indReady) continue;
      if(!ComputeAllIndicatorsAndSignals(shift))
      {
         ReportRecoveryBlocked("H1 indicator history unavailable");
         return;
      }
      if(!unprocessed) continue;

      EvaluateExits(shift, bar);
      for(int leg = 0; leg < 3; leg++)
         if(bar > g_lastProcessedBar[leg]) g_lastProcessedBar[leg] = bar;
      bool saved = SaveVirtualState();
      if(!replay) RetryPendingExits();
      if(shift == 1) MaintainProtection(true, true);
      if(saved && !replay && shift == 1 && !g_stateDirty && MaintainProtection(false) &&
         !IsMacroEntryBlocked(TimeCurrent(), g_macroStatusTxt))
         EvaluateEntries(shift, bar);
   }
   if(lastShift == 1)
   {
      if(g_recovery) SaveVirtualState();
      g_recovery = false;
      g_suppressEntries = false;
      g_recoveryWarning = false;
   }
}

int OnInit()
{
   g_initialized = false;
   g_recovery = true;
   g_suppressEntries = true;
   if(AccountInfoInteger(ACCOUNT_MARGIN_MODE) != ACCOUNT_MARGIN_MODE_RETAIL_NETTING)
   {
      Alert("AuLab NetPro3 requires a retail netting account.");
      return INIT_FAILED;
   }
   if(InpTimeframe != PERIOD_H1 || _Period != PERIOD_H1 ||
      InpBrokerUtcOffsetHours < -12 || InpBrokerUtcOffsetHours > 14 ||
      InpBrokerDstMode < 0 || InpBrokerDstMode > 2 ||
      InpMaxUpscaleRatio < 1.0 || InpMinFreeMarginPct < 0.0 || InpMinFreeMarginPct > 100.0)
   {
      Alert("AuLab requires H1 chart and inputs, valid UTC/DST settings and valid sizing limits.");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpMaxLotsPerLeg <= 0.0 || InpMaxNetLots < InpMaxLotsPerLeg || InpMaxTotalLots < InpMaxLotsPerLeg)
   {
      Alert("[AuLab NetPro3] InpMaxNetLots 必须 >= InpMaxLotsPerLeg！");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(!AcquireInstanceLock())
      return INIT_FAILED;

   g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetAsyncMode(false);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   LoadVirtualState();
   g_initialized = true;
   ComputeAllIndicatorsAndSignals(1);
   ReconcileNettingBook();
   ProcessClosedBars();
   MaintainProtection(true);
   RenderDashboard();
   PrintFormat("[AuLab NetPro3 v2.12] Ready %s %s | Dyn=%s Scale=%.2f MaxLeg=%.2f MaxNet=%.2f CatSL=%.1fATR/$%.0f Magic=%I64u",
               _Symbol, EnumToString(InpTimeframe), InpUseDynamicSizing ? "ON" : "OFF",
               InpRiskScale, InpMaxLotsPerLeg, InpMaxNetLots, InpCatastropheSlAtr, InpMaxLossUsd, InpMagicNumber);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   if(g_initialized && g_stateDirty && reason != REASON_INITFAILED) SaveVirtualState();
   ReleaseInstanceLock();
   ObjectsDeleteAll(0, HudPrefix());
   Comment("");
}

void OnTick()
{
   if(!g_initialized) return;
   RefreshLiveBrokerOffset();
   if(g_stateDirty) SaveVirtualState();
   ReconcileNettingBook();
   RetryPendingExits();
   ProcessClosedBars();
   RetryPendingExits();
   if(ExecutionClock() >= g_nextProtectionAttempt)
   {
      g_nextProtectionAttempt = ExecutionClock() + 5000;
      MaintainProtection(true);
   }
   datetime now = TimeCurrent();
   if(now != g_lastHudTs)
   {
      g_lastHudTs = now;
      IsMacroEntryBlocked(now, g_macroStatusTxt);
      RenderDashboard();
   }
}
//+------------------------------------------------------------------+
