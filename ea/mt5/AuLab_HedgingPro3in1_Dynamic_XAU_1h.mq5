//+------------------------------------------------------------------+
//|                         AuLab_HedgingPro3in1_Dynamic_XAU_1h.mq5  |
//|  AuLab 3合1动态锁仓主控EA (Hedging原生版 · 零手工单干扰)          |
//|  Leg 1 (Base+1): 首2小时 IB × CLV 线性信念 + 1h SuperTrend(4.5)  |
//|  Leg 2 (Base+2): 8H 波动率升水 × Qstick(6) + 8H SuperTrend(2.5)  |
//|  Leg 3 (Base+3): 1h ATR 升水 × TR 漂移 + 5.0 ATR 收盘吊灯        |
//|  三腿独立Magic持仓 · 动态IAR 0.04步长 · 单腿灾备硬损 · 离线非农防线|
//+------------------------------------------------------------------+
// v2.12: parity 8H sealing, same-bar exit lock, single-instance lock, Magic upper guard.
#property copyright "AuLab Quantitative Platform"
#property version   "2.12"
#property description "AuLab 3合1动态锁仓EA (Hedging原生版 · 三腿独立Magic绝不碰手工单 · 首2hIB + 8H升水Qstick + 1h升水TR · 0.04步长动态IAR)"

#include <Trade/Trade.mqh>

//--- 1. 动态仓位与三腿设置 (默认适配 $10,000 / 100x / 0.04步长 锁仓账户)
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 宿主图表周期 (固定 H1)
input bool            InpUseDynamicSizing      = true;         // true=动态IAR风险定仓(按券商步长自动扩缩); false=固定手数
input double          InpRiskScale             = 1.00;         // 动态风险倍率 (1.00=稳健0.25%/腿; 1.40=进取0.35%/腿)
input double          InpFixedLotsPerLeg       = 0.04;         // 单腿固定手数 (仅关闭动态定仓时生效)
input double          InpMaxLotsPerLeg         = 0.12;         // 单腿最大手数上限 ($10k建议0.12; $100k可调至1.00)
input double          InpMaxTotalLots          = 0.24;         // 三腿累计总持仓上限 (防三腿叠加过重; $10k稳健0.24 / $100k可调2.00)
input bool            InpEnableLeg1_First2hIb  = true;         // 启用腿1 (Base+1): 首2小时 IB × CLV SuperTrend(4.5)
input bool            InpEnableLeg2_Mtf8hCont  = true;         // 启用腿2 (Base+2): +0h 8H 波动率升水 × Qstick SuperTrend(2.5)
input bool            InpEnableLeg3_ContangoTr = true;         // 启用腿3 (Base+3): 1h ATR 升水 × TR 漂移吊灯(5.0)

input bool            InpAllowMinLotUpscale    = true;
input double          InpMaxUpscaleRatio        = 2.0;
input double          InpMinFreeMarginPct       = 25.0;

//--- 2. 单腿服务端灾害硬止损 & 离线宏观守卫 (零外部网络依赖)
input double          InpCatastropheSlAtr      = 8.0;          // 每腿独立服务端灾害硬止损 (ATR14倍数, 0=关闭; 平时由收盘线平仓)
input double          InpMaxLossUsdPerLeg      = 600.0;        // 单腿服务端绝对兜底上限 (USD, 0=不限; 与ATR硬损取更紧者)
input bool            InpBlockNfpWindow        = true;         // 每月首周五非农前后禁开新仓 (美东 07:30-09:00，不影响持仓平仓)
input bool            InpBlockMondayOpen       = true;         // 周一开盘首小时薄流动性禁开新仓 (美东周日 18:00-19:00)
input int             InpBrokerUtcOffsetHours  = 2;            // 券商服务器相对 UTC 偏移 (冬令时+2 / 夏令时+3 / 纯UTC填0)

input bool            InpAutoBrokerUtcOffset   = true;
input int             InpBrokerDstMode         = 1; // 0=Fixed, 1=EET/EEST (EU DST), 2=US DST

//--- 3. 锁仓 Magic 隔离与可视化 (手工单 Magic=0，EA 绝对不触碰手工单！)
input ulong           InpMagicNumber           = 202660;       // 锁仓主Magic基数 (三腿隔离为 Base+1 / Base+2 / Base+3，禁止填0)
input int             InpMaxSpreadPoints       = 80;           // 开仓最大允许点差 (Points, 0=不限; 平仓永不受限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示左上角暗色中文锁仓总控 HUD
input bool            InpShowChartLines        = true;         // 图表绘制三腿各自离场参考线

//--- Global runtime state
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

//--- Per-leg signals & lightweight persisted tracking (actual positions read directly from MT5!)
int                     g_legSignal[3];
int                     g_lastEntryDay[3];
ulong                   g_l3PeakTicket   = 0;
double                  g_l3PeakClose    = 0.0;
bool                    g_l3PeakReady    = false;
double                  g_l3ChandStop    = 0.0;

//+------------------------------------------------------------------+
//| Magic routing & state persistence                                |
//+------------------------------------------------------------------+
ulong LegMagic(const int idx)
{
   return InpMagicNumber + (ulong)(idx + 1);
}

string LegComment(const int idx)
{
   if(idx == 0) return StringFormat("AuLab_Hedge_L1_IB_%I64u", LegMagic(0));
   if(idx == 1) return StringFormat("AuLab_Hedge_L2_8H_%I64u", LegMagic(1));
   return StringFormat("AuLab_Hedge_L3_TR_%I64u", LegMagic(2));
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
   string scope = "HedgeA|" + AccountInfoString(ACCOUNT_SERVER) + "|" + _Symbol;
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
         Alert("[AuLab HedgePro3] 检测到同终端已有相同 Magic 的实例在运行，拒绝重复挂载以防状态互相覆盖！");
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

datetime g_entryIntent[3];
ulong g_pendingPosition[3];
ulong g_nextExitAttempt[3];
ulong g_nextProtectionAttempt = 0;

string HudPrefix()
{
   return StringFormat("AuLabHdgPro3_%I64u_", InpMagicNumber);
}

bool SaveAuxState()
{
   double state[48];
   ArrayInitialize(state, 0.0);
   for(int leg = 0; leg < 3; leg++)
   {
      int base = leg * STATE_FIELDS_PER_LEG;
      state[base] = (double)g_lastProcessedBar[leg];
      state[base + 1] = (double)g_pendingExit[leg];
      state[base + 2] = (double)g_entryIntent[leg];
      state[base + 12] = (double)(g_pendingPosition[leg] >> 32);
      state[base + 13] = (double)(uint)g_pendingPosition[leg];
      state[base + 3] = (double)g_lastEntryDay[leg];
   }
   state[36] = (double)(g_l3PeakTicket >> 32);
   state[37] = (double)(uint)g_l3PeakTicket;
   state[38] = g_l3PeakClose;
   state[39] = g_l3PeakReady ? 1.0 : 0.0;
   state[40] = g_l3ChandStop;
   g_stateDirty = !SaveStateRecord(state);
   return !g_stateDirty;
}

void LoadAuxState()
{
   double state[48];
   if(!LoadStateRecord(state)) return;
   for(int leg = 0; leg < 3; leg++)
   {
      int base = leg * STATE_FIELDS_PER_LEG;
      g_lastProcessedBar[leg] = (datetime)state[base];
      g_pendingExit[leg] = (datetime)state[base + 1];
      g_entryIntent[leg] = (datetime)state[base + 2];
      g_pendingPosition[leg] = ((ulong)state[base + 12] << 32) | (ulong)state[base + 13];
      g_lastEntryDay[leg] = (int)state[base + 3];
   }
   g_l3PeakTicket = ((ulong)state[36] << 32) | (ulong)state[37];
   g_l3PeakClose = state[38];
   g_l3PeakReady = state[39] > 0.5;
   g_l3ChandStop = state[40];
}

//+------------------------------------------------------------------+
//| DST-aware NY Trading Day, 8H Bucket Clock & Offline Macro Guard  |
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

bool XauScheduled8hTerminal(const datetime time)
{
   MqlDateTime ny;
   TimeToStruct(ServerToNyTime(time), ny);
   return ny.day_of_week >= 1 && ny.day_of_week <= 5 &&
          ny.min == 0 && (ny.hour + 7) % 8 == 7;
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

double CalcDynamicLegLots(const double atrVal, const double baseRiskPct, const double iarRank, const double convMult, const double remainingCap)
{
   double cap = MathMin(InpMaxLotsPerLeg, remainingCap);
   if(!InpUseDynamicSizing)
      return QuantizePositiveLots(InpFixedLotsPerLeg, cap);
   if(atrVal <= 1e-9) return 0.0;

   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   double perPrice = PriceValuePerLot();
   if(equity <= 0.0 || perPrice <= 1e-9) return 0.0;

   double effRiskPct = baseRiskPct * (1.5 - MathMax(0.0, MathMin(1.0, iarRank))) * MathMax(0.1, InpRiskScale);
   double riskMoney  = equity * (effRiskPct / 100.0);
   double idealLots  = (riskMoney / (atrVal * perPrice)) * MathMax(0.25, MathMin(1.0, convMult));
   return QuantizePositiveLots(idealLots, cap);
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
   const int NEED = 750;
   MqlRates rates[];
   ArraySetAsSeries(rates, false);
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

   g_iarRank1h = ComputeMidrank(atr14, last - 1, 100, g_atr14);

   // --- LEG 1: First-2h IB x CLV(6) + Wide SuperTrend(14, 4.5) ---
   RunSuperTrendSeries(h, l, c, atr14, copied, 14, 4.5, g_st1hDir, g_st1hFlip, g_st1hLine);

   int curDay = XauTradingDayKey(rates[last].time);
   bool sawPriorDay = false;
   for(int i = last; i >= 0; i--)
   {
      if(XauTradingDayKey(rates[i].time) != curDay) { sawPriorDay = true; break; }
   }
   int dayStartIdx = last;
   while(dayStartIdx > 0 && XauTradingDayKey(rates[dayStartIdx - 1].time) == curDay)
      dayStartIdx--;
   int ibCount = last - dayStartIdx + 1;
   g_ibReady = (sawPriorDay && ibCount >= 2);
   if(g_ibReady)
   {
      g_ibHigh = MathMax(h[dayStartIdx], h[dayStartIdx + 1]);
      g_ibLow  = MathMin(l[dayStartIdx], l[dayStartIdx + 1]);
   }
   else
   {
      g_ibHigh = 0.0; g_ibLow = 0.0;
   }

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
   double mo[], mh[], ml[], mc[];
   long mbId[];
   int mCount = 0;
   ArrayResize(mo, 150); ArrayResize(mh, 150); ArrayResize(ml, 150); ArrayResize(mc, 150); ArrayResize(mbId, 150);

   long curB = -1;
   double bo = 0, bh = 0, bl = 0, bc = 0;
   bool firstPartialSkipped = false;
   bool fallbackNow = false;
   for(int i = 0; i < copied; i++)
   {
      long bid = Xau8hBucketId(rates[i].time);
      if(bid != curB)
      {
         if(curB >= 0)
         {
            if(firstPartialSkipped && mCount < 150)
            {
               mo[mCount] = bo; mh[mCount] = bh; ml[mCount] = bl; mc[mCount] = bc; mbId[mCount] = curB;
               mCount++;
               fallbackNow = i == last && !XauScheduled8hTerminal(rates[i - 1].time);
            }
            firstPartialSkipped = true;
         }
         else
         {
            MqlDateTime clock;
            XauTradingClock(rates[i].time, clock);
            firstPartialSkipped = clock.min == 0 && clock.hour % 8 == 0;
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
   bool sealedNow = (curB >= 0 && firstPartialSkipped && XauScheduled8hTerminal(rates[last].time));
   if(sealedNow && mCount < 150)
   {
      mo[mCount] = bo; mh[mCount] = bh; ml[mCount] = bl; mc[mCount] = bc; mbId[mCount] = curB;
      mCount++;
   }

   g_sealed8hNow = false;
   g_legSignal[1] = 0;
   g_st8hFlip = 0;
   if(mCount >= 45)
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
         RunSuperTrendSeries(mh, ml, mc, matr10, mCount, 10, 2.5, stDir8, stFlip8, stLine8);
         g_st8hDir  = stDir8;
         g_st8hLine = stLine8;

         if(sealedNow || fallbackNow)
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
//| Hedging Per-Magic Real Position Queries & Execution              |
//| STRICTLY IGNORES MANUAL ORDERS (Magic == 0) AND OTHER EAs!       |
//+------------------------------------------------------------------+
bool GetLegRealPosition(const int idx, ulong &ticketOut, int &sideOut, double &volOut, double &entryOut, double &slOut, double &pnlOut)
{
   ticketOut = 0; sideOut = 0; volOut = 0.0; entryOut = 0.0; slOut = 0.0; pnlOut = 0.0;
   ulong targetMagic = LegMagic(idx);
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || !PositionSelectByTicket(tk)) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if((ulong)PositionGetInteger(POSITION_MAGIC) != targetMagic) continue;

      long ptype = PositionGetInteger(POSITION_TYPE);
      ticketOut = tk;
      sideOut   = (ptype == POSITION_TYPE_BUY) ? 1 : -1;
      volOut    = PositionGetDouble(POSITION_VOLUME);
      entryOut  = PositionGetDouble(POSITION_PRICE_OPEN);
      slOut     = PositionGetDouble(POSITION_SL);
      pnlOut    = PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
      return true;
   }
   return false;
}

bool SelectOwnedTicket(const ulong ticket, const int leg)
{
   return ticket != 0 && PositionSelectByTicket(ticket) &&
          PositionGetString(POSITION_SYMBOL) == _Symbol &&
          (ulong)PositionGetInteger(POSITION_MAGIC) == LegMagic(leg);
}

bool HasLegOrder(const int leg)
{
   for(int i = OrdersTotal() - 1; i >= 0; i--)
      if(OrderGetTicket(i) != 0 && OrderGetString(ORDER_SYMBOL) == _Symbol &&
         (ulong)OrderGetInteger(ORDER_MAGIC) == LegMagic(leg)) return true;
   return false;
}

double TotalEaGrossLots()
{
   double total = 0.0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(PositionGetTicket(i) == 0 || PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      ulong magic = (ulong)PositionGetInteger(POSITION_MAGIC);
      if(magic >= LegMagic(0) && magic <= LegMagic(2)) total += PositionGetDouble(POSITION_VOLUME);
   }
   return total;
}

bool CheckLegEntry(MqlTradeRequest &req)
{
   double symbolGross = req.volume;
   double directional = req.volume;
   int side = OrderSide(req.type);
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(PositionGetTicket(i) == 0 || PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      double volume = PositionGetDouble(POSITION_VOLUME);
      symbolGross += volume;
      int positionSide = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? 1 : -1;
      if(positionSide == side) directional += volume;
   }
   return EntryOrderCheck(req, TotalEaGrossLots() + req.volume, symbolGross, directional);
}

double ComputeCatastropheSlPrice(const int side, const double refPx, const double lots, const bool strict)
{
   if(g_atr14 <= 1e-12 || lots <= 0.0) return 0.0;
   double perPrice = PriceValuePerLot();
   if(strict && InpMaxLossUsdPerLeg > 0.0 && perPrice <= 0.0) return 0.0;
   double dist = 0.0;
   if(InpCatastropheSlAtr > 0.0) dist = InpCatastropheSlAtr * g_atr14;
   if(InpMaxLossUsdPerLeg > 0.0 && perPrice > 1e-9)
   {
      double usdDist = InpMaxLossUsdPerLeg / (lots * perPrice);
      dist = (dist > 0.0) ? MathMin(dist, usdDist) : usdDist;
   }
   if(dist <= 0.0) return 0.0;

   double point = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   double tick = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   if(point <= 0.0 || tick <= 0.0) return 0.0;
   double stopDist = MathMax(point, SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * point);
   double quote = SymbolInfoDouble(_Symbol, side > 0 ? SYMBOL_BID : SYMBOL_ASK);
   if(quote <= 0.0) return 0.0;
   double sl = refPx - side * dist;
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

void ArmPendingExit(const int leg, const datetime bar, const string reason)
{
   if(g_pendingExit[leg] != 0) return;
   ulong ticket; int side; double volume, entry, sl, pnl;
   if(!GetLegRealPosition(leg, ticket, side, volume, entry, sl, pnl)) return;
   g_pendingPosition[leg] = (ulong)PositionGetInteger(POSITION_IDENTIFIER);
   g_pendingExit[leg] = bar;
   g_nextExitAttempt[leg] = 0;
   PrintFormat("AuLab: exit armed magic=%I64u bar=%s reason=%s",
               LegMagic(leg), TimeToString(bar), reason);
}

bool PendingPositionClosed(const int leg)
{
   ulong identifier = g_pendingPosition[leg];
   if(identifier == 0) return true;
   if(!HistorySelectByPosition(identifier)) return false;
   double opened = 0.0, closed = 0.0;
   for(int i = 0; i < HistoryDealsTotal(); i++)
   {
      ulong deal = HistoryDealGetTicket(i);
      if(deal == 0) continue;
      double volume = HistoryDealGetDouble(deal, DEAL_VOLUME);
      long entry = HistoryDealGetInteger(deal, DEAL_ENTRY);
      if(entry == DEAL_ENTRY_IN) opened += volume;
      else if(entry == DEAL_ENTRY_OUT || entry == DEAL_ENTRY_OUT_BY) closed += volume;
   }
   return opened > 0.0 && closed + 1e-9 >= opened;
}

bool ReconcilePendingLeg(const int leg)
{
   if(g_pendingExit[leg] == 0 || g_entryIntent[leg] != 0 || HasLegOrder(leg)) return false;
   ulong ticket; int side; double volume, entry, sl, pnl;
   if(GetLegRealPosition(leg, ticket, side, volume, entry, sl, pnl) || !PendingPositionClosed(leg))
      return false;
   g_pendingExit[leg] = 0;
   g_pendingPosition[leg] = 0;
   return true;
}

void RetryPendingExits()
{
   if(!MQLInfoInteger(MQL_TESTER) && !TerminalInfoInteger(TERMINAL_CONNECTED)) return;
   ulong now = ExecutionClock();
   bool changed = false;
   for(int leg = 0; leg < 3; leg++)
   {
      if(g_pendingExit[leg] == 0 || now < g_nextExitAttempt[leg] || HasLegOrder(leg)) continue;
      ulong ticket; int side; double volume, entry, sl, pnl;
      if(!GetLegRealPosition(leg, ticket, side, volume, entry, sl, pnl))
      {
         if(ReconcilePendingLeg(leg)) changed = true;
         continue;
      }
      if(!TradeSessionOpen()) continue;

      g_nextExitAttempt[leg] = now + 5000;
      for(int i = PositionsTotal() - 1; i >= 0; i--)
      {
         ulong current = PositionGetTicket(i);
         if(!SelectOwnedTicket(current, leg)) continue;
         g_trade.SetExpertMagicNumber(LegMagic(leg));
         g_trade.PositionClose(current, InpSlippagePoints);
         uint retcode = g_trade.ResultRetcode();
         bool filled = ConfirmedDeal();
         bool remaining = SelectOwnedTicket(current, leg);
         PrintFormat("AuLab: exit ticket=%I64u ret=%u confirmed=%d remaining=%d",
                     current, retcode, (int)filled, (int)remaining);
         if(UncertainExecution(retcode))
         {
            g_nextExitAttempt[leg] = now + 30000;
            break;
         }
      }
      if(ReconcilePendingLeg(leg)) changed = true;
   }
   if(changed) SaveAuxState();
}

bool OpenLegPosition(const int leg, const int side, const double lots)
{
   if(side == 0 || lots <= 0.0 || g_pendingExit[leg] != 0 || !TradeSessionOpen()) return false;
   for(int i = 0; i < 3; i++)
      if(g_entryIntent[i] != 0 || HasLegOrder(i)) return false;
   if(InpMaxSpreadPoints > 0 && SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > InpMaxSpreadPoints)
      return false;

   MqlTradeRequest req;
   double price = SymbolInfoDouble(_Symbol, side > 0 ? SYMBOL_ASK : SYMBOL_BID);
   double sl = ComputeCatastropheSlPrice(side, price, lots, true);
   if(DisasterSlEnabled() && sl <= 0.0) return false;
   MarketRequest(req, side, lots, LegMagic(leg), sl, LegComment(leg));
   req.price = price;
   if(!CheckLegEntry(req)) return false;

   g_entryIntent[leg] = TimeCurrent();
   if(!SaveAuxState())
   {
      g_entryIntent[leg] = 0;
      return false;
   }
   g_trade.SetExpertMagicNumber(req.magic);
   g_trade.PositionOpen(req.symbol, req.type, req.volume, req.price, req.sl, 0.0, req.comment);
   uint retcode = g_trade.ResultRetcode();
   ulong ticket; int liveSide; double volume, entry, liveSl, pnl;
   bool filled = ConfirmedDeal();
   bool opened = filled && GetLegRealPosition(leg, ticket, liveSide, volume, entry, liveSl, pnl) &&
                 liveSide == side && volume > 0.0;
   if(opened || (!filled && !UncertainExecution(retcode))) g_entryIntent[leg] = 0;
   PrintFormat("AuLab: entry magic=%I64u requested=%.8f ret=%u confirmed_open=%d",
               req.magic, lots, retcode, (int)opened);
   return opened;
}

bool DisasterSlEnabled()
{
   return InpCatastropheSlAtr > 0.0 || InpMaxLossUsdPerLeg > 0.0;
}

bool MaintainProtection(const bool repair)
{
   if(!DisasterSlEnabled()) return true;
   bool protectedAll = true;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      ulong magic = (ulong)PositionGetInteger(POSITION_MAGIC);
      if(magic < LegMagic(0) || magic > LegMagic(2) || PositionGetDouble(POSITION_SL) > 0.0) continue;
      int leg = (int)(magic - LegMagic(0));
      int side = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? 1 : -1;
      if(repair && g_atr14 > 0.0 && TradeSessionOpen())
      {
         double sl = ComputeCatastropheSlPrice(side, PositionGetDouble(POSITION_PRICE_OPEN),
                                               PositionGetDouble(POSITION_VOLUME), false);
         double tp = PositionGetDouble(POSITION_TP);
         if(sl > 0.0)
         {
            g_trade.SetExpertMagicNumber(magic);
            g_trade.PositionModify(ticket, sl, tp);
            uint retcode = g_trade.ResultRetcode();
            if(!SelectOwnedTicket(ticket, leg) || PositionGetDouble(POSITION_SL) > 0.0) continue;
            PrintFormat("AuLab: disaster SL repair unconfirmed ticket=%I64u ret=%u", ticket, retcode);
         }
      }
      protectedAll = false;
   }
   return protectedAll;
}

//+------------------------------------------------------------------+
//| Dark Chinese Hedging HUD & Chart Lines                           |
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

void RenderDashboard()
{
   if(MQLInfoInteger(MQL_TESTER) != 0 && MQLInfoInteger(MQL_VISUAL_MODE) == 0) return;
   string pfx = HudPrefix();
   string cd = FormatCountdown(iTime(_Symbol, InpTimeframe, 0));
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);

   ulong tk[3]; int side[3]; double vol[3], entry[3], sl[3], pnl[3];
   bool hasPos[3];
   double totalSignedLots = 0.0, totalGrossLots = 0.0, totalPnl = 0.0;
   for(int i = 0; i < 3; i++)
   {
      hasPos[i] = GetLegRealPosition(i, tk[i], side[i], vol[i], entry[i], sl[i], pnl[i]);
      if(hasPos[i])
      {
         totalSignedLots += (double)side[i] * vol[i];
         totalGrossLots  += vol[i];
         totalPnl        += pnl[i];
      }
   }

   // Chart reference lines (only drawn when that leg holds an active ticket)
   UpsertHLine(pfx + "Line_ST1h", hasPos[0] ? g_st1hLine   : 0.0, clrDodgerBlue, STYLE_DOT,  "腿1 ST(4.5)离场线");
   UpsertHLine(pfx + "Line_ST8h", hasPos[1] ? g_st8hLine   : 0.0, clrViolet,     STYLE_DOT,  "腿2 8H-ST(2.5)离场线");
   UpsertHLine(pfx + "Line_Ch3",  hasPos[2] ? g_l3ChandStop : 0.0, clrGold,      STYLE_DASH, "腿3 5ATR吊灯线");

   if(!InpShowDashboard)
   {
      ObjectsDeleteAll(0, pfx + "Hud_");
      Comment(StringFormat("AuLab HedgePro3 | EA总仓:%.2f(净%+.2f) | 浮盈:%+.1f | %s | %s",
                           totalGrossLots, totalSignedLots, totalPnl, g_macroStatusTxt, cd));
      return;
   }

   Comment("");
   UpsertHudBg(pfx + "Hud_Bg", 14, 24, 650, 248);
   string modeTag = InpUseDynamicSizing
      ? StringFormat("动态IAR×%.2f · 单腿%.2f/总%.2f", InpRiskScale, InpMaxLotsPerLeg, InpMaxTotalLots)
      : StringFormat("固定%.2f/腿 · 总上限%.2f", InpFixedLotsPerLeg, InpMaxTotalLots);
   UpsertHudLabel(pfx + "Hud_T", 26, 32,
                  StringFormat("AuLab 3合1动态锁仓EA (Hedging隔离) | %s·%s | %s",
                               _Symbol, EnumToString(InpTimeframe), modeTag),
                  clrGold, 9, true);

   color sumClr = (totalPnl > 0.0) ? clrLimeGreen : ((totalPnl < 0.0) ? clrTomato : clrSilver);
   UpsertHudLabel(pfx + "Hud_Sum", 26, 58,
                  StringFormat("EA持仓(不含手工单): 总 %.2f手 (净 %+.2f手)  |  EA浮盈: %+.2f USD",
                               totalGrossLots, totalSignedLots, totalPnl),
                  sumClr, 9, true);

   bool en[3];
   en[0] = InpEnableLeg1_First2hIb;
   en[1] = InpEnableLeg2_Mtf8hCont;
   en[2] = InpEnableLeg3_ContangoTr;
   string names[3];
   names[0] = "腿1 首2hIB";
   names[1] = "腿2 8H升水";
   names[2] = "腿3 1h升水";
   double exits[3];
   exits[0] = g_st1hLine;
   exits[1] = g_st8hLine;
   exits[2] = g_l3ChandStop;

   for(int i = 0; i < 3; i++)
   {
      string rowTxt;
      color rowClr = clrLightSteelBlue;
      if(!en[i])
         rowTxt = StringFormat("%s (#%I64u): 已停用", names[i], LegMagic(i));
      else if(!hasPos[i])
         rowTxt = StringFormat("%s (#%I64u): 空仓待机", names[i], LegMagic(i));
      else
      {
         rowTxt = StringFormat("%s (#%I64u): %s %.2f手 @%.1f | 离场:%.1f | 灾SL:%.1f | %+.1f$",
                               names[i], LegMagic(i), side[i] > 0 ? "多" : "空",
                               vol[i], entry[i], exits[i], sl[i], pnl[i]);
         rowClr = (side[i] > 0) ? clrMediumSeaGreen : clrTomato;
      }
      UpsertHudLabel(pfx + StringFormat("Hud_L%d", i + 1), 26, 86 + i * 24, rowTxt, rowClr, 9);
   }

   UpsertHudLabel(pfx + "Hud_Ind", 26, 162,
                  StringFormat("1h ATR:%.1f(IAR%.0f%%) CLV:%.2f | 8H升水:%.2f | 1h升水:%.2f TR漂移:%.2f",
                               g_atr14, g_iarRank1h * 100.0, g_clv6, g_contango8h, g_contango1h, g_trDrift10),
                  clrDeepSkyBlue, 9);

   bool isRed = (StringFind(g_macroStatusTxt, "红灯") >= 0);
   UpsertHudLabel(pfx + "Hud_Mac", 26, 188,
                  StringFormat("离线守卫: %s  |  点差:%d/%d  |  K线倒计时:%s",
                               g_macroStatusTxt, (int)spread, InpMaxSpreadPoints, cd),
                  isRed ? clrOrangeRed : clrMediumSeaGreen, 9, isRed);

   UpsertHudLabel(pfx + "Hud_Foot", 26, 214,
                  StringFormat("单腿灾备SL: %.1fATR / $%.0f  |  净值:$%.0f  |  绝不触碰手工单(Magic=0)",
                               InpCatastropheSlAtr, InpMaxLossUsdPerLeg, AccountInfoDouble(ACCOUNT_EQUITY)),
                  clrDarkGray, 8);
   ChartRedraw(0);
}

//+------------------------------------------------------------------+
//| Lifecycle & Bar Close Engine                                     |
//+------------------------------------------------------------------+
void EvaluateExits(const int shift, const datetime bar)
{
   double closePx = iClose(_Symbol, PERIOD_H1, shift);
   // 1. Evaluate independent EXITS on each leg's real MT5 ticket (NEVER blocked by macro guard!)
   // Leg 0 (First-2h IB): Wide 1h SuperTrend(14, 4.5) flip exit
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      if(bar <= g_lastProcessedBar[0] || g_pendingExit[0] != 0) {}
      else if(GetLegRealPosition(0, tk, side, vol, entry, sl, pnl))
      {
         datetime opened = (datetime)PositionGetInteger(POSITION_TIME);
         if(opened < bar + 3600)
         {
            if(!InpEnableLeg1_First2hIb)
               ArmPendingExit(0, bar, "leg_disabled");
            else if(g_st1hFlip == -side)
               ArmPendingExit(0, bar, "supertrend_1h_flip");
         }
      }
   }

   // Leg 1 (+0h 8H Contango Qstick): 8H SuperTrend(10, 2.5) flip exit on 8H seal
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      if(bar <= g_lastProcessedBar[1] || g_pendingExit[1] != 0) {}
      else if(GetLegRealPosition(1, tk, side, vol, entry, sl, pnl))
      {
         datetime opened = (datetime)PositionGetInteger(POSITION_TIME);
         if(opened < bar + 3600)
         {
            if(!InpEnableLeg2_Mtf8hCont)
               ArmPendingExit(1, bar, "leg_disabled");
            else if(g_sealed8hNow && g_st8hFlip == -side)
               ArmPendingExit(1, bar, "supertrend_8h_flip");
         }
      }
   }

   // Leg 2 (1h Contango TR Drift): Pure 5.0 ATR close-based Chandelier exit (keyed by real ticket!)
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      if(bar <= g_lastProcessedBar[2] || g_pendingExit[2] != 0) {}
      else if(GetLegRealPosition(2, tk, side, vol, entry, sl, pnl))
      {
         datetime opened = (datetime)PositionGetInteger(POSITION_TIME);
         if(opened < bar + 3600)
         {
            if((ulong)PositionGetInteger(POSITION_IDENTIFIER) != g_l3PeakTicket)
            {
               g_l3PeakTicket = (ulong)PositionGetInteger(POSITION_IDENTIFIER);
               g_l3PeakClose  = closePx;
               g_l3PeakReady  = true;
            }
            else if(!g_l3PeakReady)
            {
               g_l3PeakClose = closePx;
               g_l3PeakReady = true;
            }
            else
            {
               g_l3PeakClose = (side > 0) ? MathMax(g_l3PeakClose, closePx) : MathMin(g_l3PeakClose, closePx);
            }
            double w = 5.0 * g_atr14;
            g_l3ChandStop = (side > 0) ? (g_l3PeakClose - w) : (g_l3PeakClose + w);

            if(!InpEnableLeg3_ContangoTr)
               ArmPendingExit(2, bar, "leg_disabled");
            else if((double)side * (g_l3PeakClose - closePx) >= w)
               ArmPendingExit(2, bar, "chandelier_5atr_exit");
         }
      }
      else
      {
         g_l3PeakTicket = 0;
         g_l3PeakClose  = 0.0;
         g_l3PeakReady  = false;
         g_l3ChandStop  = 0.0;
      }
   }

}

void EvaluateEntries(const int shift, const datetime bar, const bool &closedThisBar[])
{
   double closePx = iClose(_Symbol, PERIOD_H1, shift);
   int dayKey = XauTradingDayKey(bar);
   // Leg 0: First-2h IB x CLV
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      bool hasPos = GetLegRealPosition(0, tk, side, vol, entry, sl, pnl);
      if(!closedThisBar[0] && InpEnableLeg1_First2hIb && !hasPos && g_legSignal[0] != 0 && g_lastEntryDay[0] != dayKey)
      {
         double rem = MathMax(0.0, InpMaxTotalLots - TotalEaGrossLots());
         double lots0 = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, g_convScale, rem);
         if(lots0 > 0.0 && OpenLegPosition(0, g_legSignal[0], lots0))
            g_lastEntryDay[0] = dayKey;
      }
   }

   // Leg 1: +0h 8H Contango x Qstick (only on 8H seal)
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      bool hasPos = GetLegRealPosition(1, tk, side, vol, entry, sl, pnl);
      if(!closedThisBar[1] && InpEnableLeg2_Mtf8hCont && g_sealed8hNow && !hasPos && g_legSignal[1] != 0 && g_lastEntryDay[1] != dayKey)
      {
         double rem = MathMax(0.0, InpMaxTotalLots - TotalEaGrossLots());
         double lots1 = CalcDynamicLegLots(g_atr14_8h, 0.50, g_iarRank8h, 1.0, rem);
         if(lots1 > 0.0 && OpenLegPosition(1, g_legSignal[1], lots1))
            g_lastEntryDay[1] = dayKey;
      }
   }

   // Leg 2: 1h Contango x TR Drift
   {
      ulong tk; int side; double vol, entry, sl, pnl;
      bool hasPos = GetLegRealPosition(2, tk, side, vol, entry, sl, pnl);
      if(!closedThisBar[2] && InpEnableLeg3_ContangoTr && !hasPos && g_legSignal[2] != 0 && g_lastEntryDay[2] != dayKey)
      {
         double rem = MathMax(0.0, InpMaxTotalLots - TotalEaGrossLots());
         double lots2 = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, 1.0, rem);
         if(lots2 > 0.0 && OpenLegPosition(2, g_legSignal[2], lots2))
         {
            g_lastEntryDay[2] = dayKey;
            g_l3PeakReady = false;
            g_l3ChandStop = closePx - (double)g_legSignal[2] * 5.0 * g_atr14;
         }
      }
   }
   SaveAuxState();
}

bool PrepareBarReplay(const datetime latest)
{
   for(int leg = 0; leg < 3; leg++)
   {
      ulong ticket; int side; double volume, entry, sl, pnl;
      if(!GetLegRealPosition(leg, ticket, side, volume, entry, sl, pnl))
      {
         g_lastProcessedBar[leg] = latest;
         continue;
      }
      if(g_lastProcessedBar[leg] != 0) continue;
      // An upgrade with no bookmark can reconstruct exits from the position's opening bar.
      datetime opened = (datetime)PositionGetInteger(POSITION_TIME);
      int shift = iBarShift(_Symbol, PERIOD_H1, opened, false);
      if(shift < 0) return false;
      g_lastProcessedBar[leg] = iTime(_Symbol, PERIOD_H1, shift + 1);
      if(g_lastProcessedBar[leg] <= 0) return false;
   }
   return true;
}

void RecordEntryDay(const int leg, const datetime time)
{
   int shift = iBarShift(_Symbol, PERIOD_H1, time, false);
   datetime signal = shift < 0 ? 0 : iTime(_Symbol, PERIOD_H1, shift + 1);
   if(signal > 0) g_lastEntryDay[leg] = MathMax(g_lastEntryDay[leg], XauTradingDayKey(signal));
}

void ReconcileEntryIntents()
{
   if(!MQLInfoInteger(MQL_TESTER) && !TerminalInfoInteger(TERMINAL_CONNECTED)) return;
   datetime now = TimeCurrent();
   datetime oldest = now;
   for(int i = 0; i < 3; i++)
      if(g_entryIntent[i] != 0 && g_entryIntent[i] < oldest) oldest = g_entryIntent[i];
   if(oldest == now || !HistorySelect(oldest, now)) return;

   bool changed = false;
   for(int i = HistoryDealsTotal() - 1; i >= 0; i--)
   {
      ulong deal = HistoryDealGetTicket(i);
      if(deal == 0 || HistoryDealGetString(deal, DEAL_SYMBOL) != _Symbol ||
         HistoryDealGetInteger(deal, DEAL_ENTRY) != DEAL_ENTRY_IN ||
         HistoryDealGetDouble(deal, DEAL_VOLUME) <= 0.0) continue;
      ulong magic = (ulong)HistoryDealGetInteger(deal, DEAL_MAGIC);
      if(magic < LegMagic(0) || magic > LegMagic(2)) continue;
      int leg = (int)(magic - LegMagic(0));
      datetime dealTime = (datetime)HistoryDealGetInteger(deal, DEAL_TIME);
      if(g_entryIntent[leg] == 0 || dealTime < g_entryIntent[leg]) continue;
      RecordEntryDay(leg, g_entryIntent[leg]);
      g_entryIntent[leg] = 0;
      changed = true;
   }
   for(int leg = 0; leg < 3; leg++)
   {
      if(g_entryIntent[leg] != 0 && now - g_entryIntent[leg] > 30 && !HasLegOrder(leg))
      {
         g_entryIntent[leg] = 0;
         changed = true;
      }
   }
   if(changed) SaveAuxState();
}

void OnTradeTransaction(const MqlTradeTransaction &trans, const MqlTradeRequest &request,
                        const MqlTradeResult &result)
{
   if(!g_initialized || trans.type != TRADE_TRANSACTION_DEAL_ADD || !HistoryDealSelect(trans.deal) ||
      HistoryDealGetString(trans.deal, DEAL_SYMBOL) != _Symbol) return;
   ulong magic = (ulong)HistoryDealGetInteger(trans.deal, DEAL_MAGIC);
   int leg = (int)(magic - LegMagic(0));
   if(magic < LegMagic(0) || magic > LegMagic(2))
   {
      ulong identifier = (ulong)HistoryDealGetInteger(trans.deal, DEAL_POSITION_ID);
      leg = -1;
      for(int i = 0; i < 3; i++)
         if(g_pendingPosition[i] != 0 && g_pendingPosition[i] == identifier) leg = i;
      if(leg < 0) return;
   }

   PrintFormat("AuLab: broker deal=%I64u position=%I64u volume=%.8f reason=%s",
               trans.deal, trans.position, HistoryDealGetDouble(trans.deal, DEAL_VOLUME),
               EnumToString((ENUM_DEAL_REASON)HistoryDealGetInteger(trans.deal, DEAL_REASON)));
   if(HistoryDealGetInteger(trans.deal, DEAL_ENTRY) == DEAL_ENTRY_IN &&
      HistoryDealGetDouble(trans.deal, DEAL_VOLUME) > 0.0)
   {
      datetime intended = g_entryIntent[leg];
      if(intended == 0) intended = (datetime)HistoryDealGetInteger(trans.deal, DEAL_TIME);
      RecordEntryDay(leg, intended);
      g_entryIntent[leg] = 0;
   }
   ReconcilePendingLeg(leg);
   SaveAuxState();
   MaintainProtection(true);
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
      bool closedThisBar[3];
      for(int leg = 0; leg < 3; leg++)
         closedThisBar[leg] = g_pendingExit[leg] == bar;
      for(int leg = 0; leg < 3; leg++)
         if(bar > g_lastProcessedBar[leg]) g_lastProcessedBar[leg] = bar;
      bool saved = SaveAuxState();
      if(!replay) RetryPendingExits();
      if(saved && !replay && shift == 1 && !g_stateDirty && MaintainProtection(false) &&
         !IsMacroEntryBlocked(TimeCurrent(), g_macroStatusTxt))
         EvaluateEntries(shift, bar, closedThisBar);
   }
   if(lastShift == 1)
   {
      if(g_recovery) SaveAuxState();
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
   if(InpTimeframe != PERIOD_H1 || _Period != PERIOD_H1 ||
      InpBrokerUtcOffsetHours < -12 || InpBrokerUtcOffsetHours > 14 ||
      InpBrokerDstMode < 0 || InpBrokerDstMode > 2 ||
      InpMaxUpscaleRatio < 1.0 || InpMinFreeMarginPct < 0.0 || InpMinFreeMarginPct > 100.0)
   {
      Alert("AuLab requires H1 chart and inputs, valid UTC/DST settings and valid sizing limits.");
      return INIT_PARAMETERS_INCORRECT;
   }

   if(InpMagicNumber == 0 || InpMagicNumber > ULONG_MAX - 3)
   {
      Alert("[AuLab HedgePro3] 锁仓版 EA 禁止设 InpMagicNumber=0！请设为非零基数(如 202660)以隔离手工单。");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpMaxLotsPerLeg <= 0.0 || InpMaxTotalLots < InpMaxLotsPerLeg)
   {
      Alert("[AuLab HedgePro3] InpMaxTotalLots 必须 >= InpMaxLotsPerLeg！");
      return INIT_PARAMETERS_INCORRECT;
   }

   long marginMode = AccountInfoInteger(ACCOUNT_MARGIN_MODE);
   if(marginMode != ACCOUNT_MARGIN_MODE_RETAIL_HEDGING)
   {
      Alert("[AuLab HedgePro3] 检测到当前账户不是锁仓(Hedging)模式！净持仓账户请使用 AuLab_NettingPro3in1_Dynamic_XAU_1h.mq5。");
      return INIT_FAILED;
   }

   if(!ResolveFillingMode(_Symbol, g_fillingMode))
      return INIT_FAILED;

   if(!AcquireInstanceLock())
      return INIT_FAILED;

   g_trade.SetAsyncMode(false);
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   g_trade.SetTypeFilling(g_fillingMode);

   LoadAuxState();
   g_initialized = true;
   ComputeAllIndicatorsAndSignals(1);
   ReconcileEntryIntents();
   ProcessClosedBars();
   MaintainProtection(true);
   RenderDashboard();
   PrintFormat("[AuLab HedgePro3 v2.12] Ready %s %s | Magics=%I64u/%I64u/%I64u | Dyn=%s Scale=%.2f MaxLeg=%.2f MaxTot=%.2f",
               _Symbol, EnumToString(InpTimeframe), LegMagic(0), LegMagic(1), LegMagic(2),
               InpUseDynamicSizing ? "ON" : "OFF", InpRiskScale, InpMaxLotsPerLeg, InpMaxTotalLots);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   if(g_initialized && g_stateDirty && reason != REASON_INITFAILED) SaveAuxState();
   ReleaseInstanceLock();
   ObjectsDeleteAll(0, HudPrefix());
   Comment("");
}

void OnTick()
{
   if(!g_initialized) return;
   RefreshLiveBrokerOffset();
   if(g_stateDirty) SaveAuxState();
   ReconcileEntryIntents();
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
