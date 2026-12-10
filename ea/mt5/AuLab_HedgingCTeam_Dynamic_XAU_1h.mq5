// AuLab C-Team, hedging coordinator v2.11
// 202681 Contango TR Drift ST | 202682 Daily Wick-SAR | 202683 6H Calm Qstick ST
// H1 signal clock, independent owned tickets, H1 ATR/IAR sizing on all three legs.
#property copyright "AuLab Quantitative Platform"
#property version   "2.11"
#property description "AuLab C-Team · Hedging · Contango TR Drift ST / 1D Wick-SAR / 6H Calm Qstick ST"

#include <Trade/Trade.mqh>

//--- 1. 动态仓位与三腿设置 (默认适配 $10,000 / 100x / 0.04步长 锁仓账户)
input ENUM_TIMEFRAMES InpTimeframe             = PERIOD_H1;    // 宿主图表周期 (固定 H1)
input bool            InpUseDynamicSizing      = true;         // true=动态IAR风险定仓(按券商步长自动扩缩); false=固定手数
input double          InpRiskScale             = 1.00;         // 动态风险倍率 (1.00=稳健0.25%/腿; 1.40=进取0.35%/腿)
input double          InpFixedLotsPerLeg       = 0.04;         // 单腿固定手数 (仅关闭动态定仓时生效)
input double          InpMaxLotsPerLeg         = 0.12;         // 单腿最大手数上限 ($10k建议0.12; $100k可调至1.00)
input double          InpMaxTotalLots          = 0.24;         // 三腿累计总持仓上限 (防三腿叠加过重; $10k稳健0.24 / $100k可调2.00)
input bool InpEnableContango = true;   // 202681: H1 Contango × TR Drift ST
input bool InpEnableDailySar = true;   // 202682: Daily SMA20 × CLV5 Wick-SAR
input bool InpEnableCalm6h = true;      // 202683: 6H Calm ATR × Qstick ST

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
input ulong           InpMagicNumber           = 202680;       // 锁仓主Magic基数 (三腿隔离为 Base+1 / Base+2 / Base+3，禁止填0)
input int             InpMaxSpreadPoints       = 80;           // 开仓最大允许点差 (Points, 0=不限; 平仓永不受限)
input uint            InpSlippagePoints        = 30;           // 允许滑点 (Points)
input bool            InpShowDashboard         = true;         // 显示左上角暗色中文锁仓总控 HUD

//--- Global runtime state
CTrade                  g_trade;
ENUM_ORDER_TYPE_FILLING g_fillingMode    = ORDER_FILLING_FOK;
bool                    g_initialized    = false;
bool                    g_indReady       = false;
datetime                g_lastHudTs      = 0;
string                  g_macroStatusTxt = "绿灯常规";

double g_atr14 = 0.0, g_iarRank1h = 0.5;
double g_dailyAtr = 0.0;
int g_legSignal[3], g_signalDay[3], g_lastEntryDay[3], g_intentDay[3];
int g_dailySealCount = 0;
bool g_exitLong[3], g_exitShort[3], g_hadPosition[3];
ulong g_sarPosition = 0;
double g_sarAtr = 0.0, g_sar = 0.0, g_sarExtreme = 0.0, g_sarAf = 0.02;
struct SealedBar
{
   double opening, high, low, close;
   int day, at;
};
SealedBar g_daily[];

ulong LegMagic(const int idx)
{
   return InpMagicNumber + (ulong)(idx + 1);
}

string LegComment(const int leg)
{
   return StringFormat("AuLab_C_%I64u", LegMagic(leg));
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
   string scope = "HedgeC|" + AccountInfoString(ACCOUNT_SERVER) + "|" + _Symbol;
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
   return StringFormat("AuLabHdgCTeam_%I64u_", InpMagicNumber);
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
      state[base + 4] = (double)g_intentDay[leg];
   }
   state[36] = (double)(g_sarPosition >> 32);
   state[37] = (double)(uint)g_sarPosition;
   state[38] = g_sar;
   state[39] = g_sarExtreme;
   state[40] = g_sarAf;
   state[41] = g_sarAtr;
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
      g_intentDay[leg] = (int)state[base + 4];
   }
   g_sarPosition = ((ulong)state[36] << 32) | (ulong)state[37];
   g_sar = state[38];
   g_sarExtreme = state[39];
   g_sarAf = state[40];
   g_sarAtr = state[41];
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

   double incremental = 0.0;
   double floor = AccountInfoDouble(ACCOUNT_EQUITY) * InpMinFreeMarginPct / 100.0;
   if(!OrderCalcMargin(req.type, req.symbol, req.volume, req.price, incremental) ||
      AccountInfoDouble(ACCOUNT_MARGIN_FREE) - incremental <= floor)
   {
      Print("AuLab: current free margin below configured reserve");
      return false;
   }
   MqlTradeCheckResult check = {};
   if(!OrderCheck(req, check) || (check.retcode != 0 && check.retcode != TRADE_RETCODE_DONE) ||
      check.margin_free <= floor)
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
//| C-Team causal H1 and macro signals
// Signals from contango_tr_drift_st, mtf_1d_wick_sar and mtf_6h_calm_qstick_st.
bool XauScheduledHour(const datetime ny)
{
   MqlDateTime t;
   TimeToStruct(ny, t);
   return t.day_of_week != 6 && !(t.day_of_week == 5 && t.hour >= 17) &&
          !(t.day_of_week == 0 && t.hour < 17);
}

long XauBucket(const datetime ny, const int hours)
{
   MqlDateTime t;
   TimeToStruct(ny + 7 * 3600, t);
   long day = (long)t.year * 10000 + t.mon * 100 + t.day;
   return day * 10 + t.hour / hours;
}

int SealMacroBars(const MqlRates &rates[], const datetime &nyTimes[], const int n,
                  const int hours, SealedBar &sealed[])
{
   ArrayResize(sealed, n);
   SealedBar pending;
   ZeroMemory(pending);
   int count = 0, firstDay = 0;
   long active = -1;
   bool inProgress = false, canSeal = false;
   for(int i = 0; i < n; i++)
   {
      datetime ny = nyTimes[i];
      if(!XauScheduledHour(ny)) continue;
      long bucket = XauBucket(ny, hours);
      if(bucket != active)
      {
         if(inProgress && canSeal)
         {
            pending.at = i;
            sealed[count++] = pending;
         }
         int day = (int)(bucket / 10);
         if(active < 0)
         {
            firstDay = day;
            MqlDateTime clock;
            TimeToStruct(ny + 7 * 3600, clock);
            canSeal = clock.hour % hours == 0 && clock.min == 0 && clock.sec == 0;
         }
         else canSeal = true;
         if(hours == 6 && day == firstDay) canSeal = false;
         active = bucket;
         inProgress = true;
         pending.day = day;
         pending.opening = rates[i].open;
         pending.high = rates[i].high;
         pending.low = rates[i].low;
      }
      else if(inProgress)
      {
         pending.high = MathMax(pending.high, rates[i].high);
         pending.low = MathMin(pending.low, rates[i].low);
      }
      if(!inProgress) continue;
      pending.close = rates[i].close;
      datetime next = ny + 3600;
      while(!XauScheduledHour(next)) next += 3600;
      if(XauBucket(next, hours) != active)
      {
         if(canSeal)
         {
            pending.at = i;
            sealed[count++] = pending;
         }
         inProgress = false;
      }
   }
   ArrayResize(sealed, count);
   return count;
}

void MacroPrices(const SealedBar &bars[], const int n, double &h[], double &l[], double &c[])
{
   ArrayResize(h, n); ArrayResize(l, n); ArrayResize(c, n);
   for(int i = 0; i < n; i++)
   {
      h[i] = bars[i].high; l[i] = bars[i].low; c[i] = bars[i].close;
   }
}

double MeanClose(const double &c[], const int last, const int count)
{
   double total = 0;
   for(int i = last - count + 1; i <= last; i++) total += c[i];
   return total / count;
}

int SignOf(const double x)
{
   return x > 0.0 ? 1 : (x < 0.0 ? -1 : 0);
}

bool LoadSignalBars(const int shift, MqlRates &rates[], datetime &nyTimes[])
{
   int n = CopyRates(_Symbol, PERIOD_H1, shift, 2600, rates);
   if(n < 130) return false;
   ArrayResize(nyTimes, n);
   for(int i = 0; i < n; i++) nyTimes[i] = ServerToNyTime(rates[i].time);
   return true;
}

void ReadDailySeals(const SealedBar &daily[], const int nd, const int lastHour)
{
   double h[], l[], c[], atr[];
   MacroPrices(daily, nd, h, l, c);
   if(!BuildWilderAtr(h, l, c, nd, 14, atr)) return;
   int j = nd - 1;
   g_dailyAtr = atr[j];
   while(j >= 1 && daily[j].at == lastHour)
   {
      g_dailySealCount++;
      j--;
   }
   if(g_dailySealCount == 0 || nd < 75) return;
   int d = nd - 1;
   g_signalDay[1] = daily[d].day;
   int side = SignOf(c[d] - MeanClose(c, d, 20));
   double clv = 0.0;
   for(int i = d - 4; i <= d; i++)
      if(h[i] > l[i]) clv += (2 * c[i] - h[i] - l[i]) / (h[i] - l[i]);
   if(side * (c[d - 1] - MeanClose(c, d - 1, 20)) <= 0 && side * clv > 1.25)
      g_legSignal[1] = side;
}

void ReadSixHourSeals(const MqlRates &rates[], const datetime &nyTimes[], const int n)
{
   SealedBar bars[];
   int m = SealMacroBars(rates, nyTimes, n, 6, bars);
   int j = m - 1;
   if(m < 17 || bars[j].at != n - 1) return;
   double h[], l[], c[], atr[];
   MacroPrices(bars, m, h, l, c);
   if(!BuildWilderAtr(h, l, c, m, 14, atr)) return;
   int direction, flip;
   double line;
   for(int i = j; i >= 16 && bars[i].at == n - 1; i--)
   {
      RunSuperTrendSeries(h, l, c, atr, i + 1, 14, 3.0, direction, flip, line);
      if(flip < 0) g_exitLong[2] = true;
      if(flip > 0) g_exitShort[2] = true;
   }
   if(j < 44) return;
   double previous[30];
   for(int i = 0; i < 30; i++) previous[i] = atr[j - 30 + i];
   ArraySort(previous);
   if(atr[j] > (previous[14] + previous[15]) / 2) return;
   int side = c[j] > h[j - 1] ? 1 : (c[j] < l[j - 1] ? -1 : 0);
   double q = 0.0;
   for(int i = j - 13; i <= j; i++) q += bars[i].close - bars[i].opening;
   if(side * q > 0 && side * (c[j] - MeanClose(c, j, 20)) > 0)
   {
      g_legSignal[2] = side;
      g_signalDay[2] = bars[j].day;
   }
}

bool ComputeAllIndicatorsAndSignals(const int shift)
{
   MqlRates rates[];
   datetime nyTimes[];
   if(!LoadSignalBars(shift, rates, nyTimes)) return false;
   ArrayInitialize(g_legSignal, 0);
   ArrayInitialize(g_signalDay, 0);
   ArrayInitialize(g_exitLong, false);
   ArrayInitialize(g_exitShort, false);
   g_dailyAtr = 0.0;
   g_dailySealCount = 0;
   int n = ArraySize(rates);
   int j = n - 1;
   double h[], l[], c[], atr[], a5[], a20[], a10[];
   ArrayResize(h, n); ArrayResize(l, n); ArrayResize(c, n);
   for(int i = 0; i < n; i++)
   {
      h[i] = rates[i].high; l[i] = rates[i].low; c[i] = rates[i].close;
   }
   if(!BuildWilderAtr(h, l, c, n, 14, atr) || !BuildWilderAtr(h, l, c, n, 5, a5) ||
      !BuildWilderAtr(h, l, c, n, 20, a20) || !BuildWilderAtr(h, l, c, n, 10, a10) ||
      atr[j] <= 0.0 || a20[j] <= 0.0) return false;
   g_atr14 = atr[j];
   g_iarRank1h = ComputeMidrank(atr, j - 1, 100, atr[j]);
   int direction, flip;
   double line;
   RunSuperTrendSeries(h, l, c, a10, n, 10, 3.0, direction, flip, line);
   g_exitLong[0] = flip < 0;
   g_exitShort[0] = flip > 0;
   int side = c[j] > h[j - 1] ? 1 : (c[j] < l[j - 1] ? -1 : 0);
   double body = 0.0, range = 0.0;
   for(int i = j - 9; i <= j; i++)
   {
      body += c[i] - rates[i].open;
      range += MathMax(h[i], c[i - 1]) - MathMin(l[i], c[i - 1]);
   }
   if(range > 0 && a5[j] / a20[j] < 0.85 && side * body / range >= 0.35 &&
      side * (c[j] - MeanClose(c, j, 48)) > 0)
   {
      g_legSignal[0] = side;
      g_signalDay[0] = XauTradingDayKey(rates[j].time);
   }
   int nd = SealMacroBars(rates, nyTimes, n, 24, g_daily);
   ReadDailySeals(g_daily, nd, j);
   ReadSixHourSeals(rates, nyTimes, n);
   g_indReady = true;
   return true;
}

double ReconstructDailyAtr(const datetime opened)
{
   int shift = iBarShift(_Symbol, PERIOD_H1, opened, false);
   if(shift < 0) return 0;
   MqlRates rates[];
   datetime nyTimes[];
   if(!LoadSignalBars(shift + 1, rates, nyTimes)) return 0;
   SealedBar daily[];
   int n = SealMacroBars(rates, nyTimes, ArraySize(rates), 24, daily);
   double h[], l[], c[], atr[];
   MacroPrices(daily, n, h, l, c);
   return BuildWilderAtr(h, l, c, n, 14, atr) ? atr[n - 1] : 0.0;
}

bool DailyExit(const int side)
{
   int n = ArraySize(g_daily);
   for(int i = n - g_dailySealCount; i < n; i++)
   {
      double favorable = side > 0 ? g_daily[i].high : g_daily[i].low;
      double adverse = side > 0 ? g_daily[i].low : g_daily[i].high;
      double prior = side > 0 ? g_daily[i - 1].low : g_daily[i - 1].high;
      if(side * (adverse - g_sar) <= 0) return true;
      if(side * (favorable - g_sarExtreme) > 0)
      {
         g_sarExtreme = favorable;
         g_sarAf = MathMin(0.20, g_sarAf + 0.02);
      }
      double projected = g_sar + g_sarAf * (g_sarExtreme - g_sar);
      g_sar = side * MathMin(side * projected, MathMin(side * adverse, side * prior));
   }
   return false;
}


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
void RenderDashboard()
{
   if(!InpShowDashboard) return;
   Comment(StringFormat("AuLab C-Team · %s · %.2f lots · H1 ATR %.2f · %s",
                        _Symbol, TotalEaGrossLots(), g_atr14, g_macroStatusTxt));
}

bool LegEnabled(const int leg)
{
   if(leg == 0) return InpEnableContango;
   if(leg == 1) return InpEnableDailySar;
   return InpEnableCalm6h;
}

bool EvaluateExits(const int shift, const datetime bar)
{
   ArrayInitialize(g_hadPosition, false);
   for(int leg = 0; leg < 3; leg++)
   {
      if(bar <= g_lastProcessedBar[leg]) continue;
      ulong ticket; int side; double lots, entry, sl, pnl;
      if(!GetLegRealPosition(leg, ticket, side, lots, entry, sl, pnl))
      {
         if(leg == 1 && g_entryIntent[leg] == 0)
         {
            g_sarPosition = 0;
            g_sarAtr = 0.0;
         }
         continue;
      }
      g_hadPosition[leg] = true;
      if(g_pendingExit[leg] != 0) continue;
      datetime opened = (datetime)PositionGetInteger(POSITION_TIME);
      if(opened >= bar + PeriodSeconds(PERIOD_H1)) continue;
      if(!LegEnabled(leg))
      {
         ArmPendingExit(leg, bar, "leg_disabled");
         continue;
      }
      if(leg != 1)
      {
         if(side > 0 ? g_exitLong[leg] : g_exitShort[leg])
            ArmPendingExit(leg, bar, "supertrend_flip");
         continue;
      }
      ulong pid = (ulong)PositionGetInteger(POSITION_IDENTIFIER);
      if(g_sarPosition != pid)
      {
         double atr = g_sarPosition == 0 ? g_sarAtr : 0.0;
         if(atr <= 0.0) atr = ReconstructDailyAtr(opened);
         if(atr <= 0.0) return false;
         g_sarPosition = pid;
         g_sarAtr = atr;
         g_sar = entry - side * 2.5 * atr;
         g_sarExtreme = entry;
         g_sarAf = 0.02;
      }
      if(DailyExit(side)) ArmPendingExit(leg, bar, "daily_wick_sar");
   }
   return true;
}

void EvaluateEntries(const int shift, const datetime bar)
{
   for(int leg = 0; leg < 3; leg++)
   {
      if(!LegEnabled(leg) || g_hadPosition[leg] || g_legSignal[leg] == 0 ||
         g_signalDay[leg] == g_lastEntryDay[leg]) continue;
      ulong ticket; int side; double volume, entry, sl, pnl;
      if(GetLegRealPosition(leg, ticket, side, volume, entry, sl, pnl)) continue;
      double cap = MathMax(0.0, InpMaxTotalLots - TotalEaGrossLots());
      double lots = CalcDynamicLegLots(g_atr14, 0.25, g_iarRank1h, 1.0, cap);
      if(lots <= 0.0) continue;
      g_intentDay[leg] = g_signalDay[leg];
      if(leg == 1) g_sarAtr = g_dailyAtr;
      if(OpenLegPosition(leg, g_legSignal[leg], lots))
         g_lastEntryDay[leg] = g_intentDay[leg];
      if(g_entryIntent[leg] == 0) g_intentDay[leg] = 0;
      if(!SaveAuxState()) return;
   }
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
   if(g_intentDay[leg] > 0)
   {
      g_lastEntryDay[leg] = MathMax(g_lastEntryDay[leg], g_intentDay[leg]);
      g_intentDay[leg] = 0;
      return;
   }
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
      if(intended != 0) RecordEntryDay(leg, intended);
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

      if(!EvaluateExits(shift, bar))
      {
         ReportRecoveryBlocked("Daily Wick-SAR seed history unavailable");
         return;
      }
      for(int leg = 0; leg < 3; leg++)
         if(bar > g_lastProcessedBar[leg]) g_lastProcessedBar[leg] = bar;
      bool saved = SaveAuxState();
      if(!replay) RetryPendingExits();
      if(saved && !replay && shift == 1 && !g_stateDirty && MaintainProtection(false) &&
         !IsMacroEntryBlocked(TimeCurrent(), g_macroStatusTxt))
         EvaluateEntries(shift, bar);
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
      InpRiskScale <= 0.0 ||
      (!InpUseDynamicSizing && InpFixedLotsPerLeg <= 0.0) ||
      InpMaxUpscaleRatio < 1.0 || InpMinFreeMarginPct < 0.0 || InpMinFreeMarginPct > 100.0)
   {
      Alert("AuLab requires H1 chart and inputs, valid UTC/DST settings and valid sizing limits.");
      return INIT_PARAMETERS_INCORRECT;
   }

   if(InpMagicNumber == 0 || InpMagicNumber > ULONG_MAX - 3)
   {
      Alert("[AuLab HedgeCTeam] 锁仓版 EA 禁止设 InpMagicNumber=0！请设为非零基数(如 202680)以隔离手工单。");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpMaxLotsPerLeg <= 0.0 || InpMaxTotalLots < InpMaxLotsPerLeg)
   {
      Alert("[AuLab HedgeCTeam] InpMaxTotalLots 必须 >= InpMaxLotsPerLeg！");
      return INIT_PARAMETERS_INCORRECT;
   }

   long marginMode = AccountInfoInteger(ACCOUNT_MARGIN_MODE);
   if(marginMode != ACCOUNT_MARGIN_MODE_RETAIL_HEDGING)
   {
      Alert("[AuLab HedgeCTeam] 检测到当前账户不是锁仓(Hedging)模式！净持仓账户请使用 AuLab_NettingPro3in1_Dynamic_XAU_1h.mq5。");
      return INIT_FAILED;
   }

   if(AccountInfoString(ACCOUNT_CURRENCY) != "USD" ||
      SymbolInfoString(_Symbol, SYMBOL_CURRENCY_BASE) != "XAU" ||
      SymbolInfoString(_Symbol, SYMBOL_CURRENCY_PROFIT) != "USD")
   {
      Alert("AuLab C-Team requires a USD account and XAU/USD symbol.");
      return INIT_FAILED;
   }
   if(!ResolveFillingMode(_Symbol, g_fillingMode))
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
   PrintFormat("[AuLab HedgeCTeam v2.11] Ready %s %s | Magics=%I64u/%I64u/%I64u | Dyn=%s Scale=%.2f MaxLeg=%.2f MaxTot=%.2f",
               _Symbol, EnumToString(InpTimeframe), LegMagic(0), LegMagic(1), LegMagic(2),
               InpUseDynamicSizing ? "ON" : "OFF", InpRiskScale, InpMaxLotsPerLeg, InpMaxTotalLots);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   if(g_initialized && g_stateDirty && reason != REASON_INITFAILED) SaveAuxState();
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
