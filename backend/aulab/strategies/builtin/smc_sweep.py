"""SMC Liquidity Sweep + 5-factor scored FVG pullback strategy with Killzone filter and ATR Chandelier exit."""

from datetime import time
from zoneinfo import ZoneInfo

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


class SmcSweepStrategy(BaseGoldStrategy):
    strategy_id = "builtin_smc_sweep"
    strategy_name = "SMC 流动性扫荡 (FVG评分+时段过滤)"
    category = "趋势跟踪"
    description = (
        "在顺势 EMA 趋势过滤下，捕捉刺穿前 N 根高低点后强势收回的流动性扫荡，"
        "贴着极值设初始止损并用 ATR 吊灯长拿波段；支持开启五维量化评分的 FVG 回踩融合"
        "（缺口宽度/推动实体/顺势度/折溢价+OB共振/新鲜度）以及黄金核心流动时段（Killzones）过滤。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="sweep_lb", label="扫荡回看根数", type="int", default=15, min=5, max=100),
        ParamSpec(name="ema_fast", label="顺势快线 EMA", type="int", default=30, min=5, max=120),
        ParamSpec(name="ema_slow", label="顺势慢线 EMA", type="int", default=100, min=10, max=300),
        ParamSpec(name="use_fvg", label="启用 FVG 融合(0=纯扫荡,1=融合)", type="int", default=0, min=0, max=1, step=1),
        ParamSpec(name="min_gap_atr", label="FVG 最小缺口 ATR", type="float", default=0.25, min=0.05, max=2.0, step=0.05),
        ParamSpec(name="fvg_max_age", label="FVG 有效寿命(根)", type="int", default=24, min=3, max=100),
        ParamSpec(name="min_fvg_score", label="FVG 最低入场评分(0-100)", type="int", default=55, min=0, max=100, step=5),
        ParamSpec(name="use_killzone", label="核心时段过滤(0=全天,1=Killzone)", type="int", default=0, min=0, max=1, step=1),
        ParamSpec(name="stop_atr", label="初始结构止损 ATR", type="float", default=2.0, min=0.5, max=6.0, step=0.25),
        ParamSpec(name="be_atr", label="保本触发 ATR(0=禁用)", type="float", default=0.0, min=0.0, max=5.0, step=0.25),
        ParamSpec(name="trail_atr", label="吊灯追踪止损 ATR", type="float", default=5.5, min=1.0, max=10.0, step=0.25),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50),
        ParamSpec(name="risk_pct", label="每 ATR 权益占比%(0=固定手数)", type="float", default=0.0, min=0.0, max=5.0, step=0.05),
    )

    def on_init(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=int(self.param("atr_period")))
        self.ema_fast = bt.ind.EMA(self.data.close, period=int(self.param("ema_fast")))
        self.ema_slow = bt.ind.EMA(self.data.close, period=int(self.param("ema_slow")))
        lb = int(self.param("sweep_lb"))
        self.swing_hi = bt.ind.Highest(self.data.high(-1), period=lb)
        self.swing_lo = bt.ind.Lowest(self.data.low(-1), period=lb)

        # Each FVG item: [dir, top, bot, bar_idx, used, static_score]
        self._fvgs: list[list[float | int | bool]] = []
        self._bar_idx = 0
        self._last_sweep_dir = 0
        self._last_sweep_bar = -999
        self._sl_px = 0.0
        self._peak = 0.0
        self._trough = 0.0
        self._entry_px = 0.0
        self._last_pos_sign = 0

    def _in_killzone(self) -> bool:
        if int(self.param("use_killzone")) <= 0:
            return True
        dt_utc = self.bar_datetime()
        if self._instrument == "AU":
            local_t = dt_utc.astimezone(_SHANGHAI_TZ).time()
            return (
                time(9, 0) <= local_t <= time(11, 30)
                or local_t >= time(21, 0)
                or local_t <= time(1, 0)
            )
        utc_t = dt_utc.time()
        return (time(7, 0) <= utc_t <= time(11, 0)) or (time(12, 30) <= utc_t <= time(17, 0))

    def _manage_exit(self, pos_sign: int, high: float, low: float, close: float, atr_val: float) -> bool:
        if pos_sign == 0:
            return False
        trail_m = float(self.param("trail_atr"))
        be_m = float(self.param("be_atr"))
        if pos_sign > 0:
            self._peak = max(self._peak, high)
            stop = max(self._sl_px, self._peak - atr_val * trail_m)
            if be_m > 0 and (self._peak - self._entry_px) >= atr_val * be_m:
                stop = max(stop, self._entry_px)
            if close <= stop:
                self.close_position(f"smc_long_exit @ {stop:.2f}")
                return True
        else:
            self._trough = min(self._trough, low)
            stop = min(self._sl_px, self._trough + atr_val * trail_m)
            if be_m > 0 and (self._entry_px - self._trough) >= atr_val * be_m:
                stop = min(stop, self._entry_px)
            if close >= stop:
                self.close_position(f"smc_short_exit @ {stop:.2f}")
                return True
        return False

    def _score_fvg_static(
        self,
        fvg_dir: int,
        top: float,
        bot: float,
        atr_val: float,
        prev_hi: float,
        prev_lo: float,
    ) -> float:
        gap = max(0.0, top - bot)
        # 1. Gap width vs ATR (0-25)
        gap_score = min(25.0, max(5.0, 25.0 * (gap / max(1e-9, atr_val)) / 1.2))

        # 2. Impulse bar[-1] body ratio (0-20)
        o2, h2, l2, c2 = (
            float(self.data.open[-1]),
            float(self.data.high[-1]),
            float(self.data.low[-1]),
            float(self.data.close[-1]),
        )
        body_ratio = abs(c2 - o2) / max(1e-9, h2 - l2)
        body_score = min(20.0, max(0.0, ((body_ratio - 0.30) / 0.55) * 20.0))

        # 3. Premium / Discount + OB / Sweep confluence (0-20)
        range_mid = 0.5 * (prev_hi + prev_lo)
        gap_mid = 0.5 * (top + bot)
        zone_score = 10.0 if (
            (fvg_dir == 1 and gap_mid <= range_mid) or (fvg_dir == -1 and gap_mid >= range_mid)
        ) else 0.0

        o1, c1 = float(self.data.open[-2]), float(self.data.close[-2])
        has_ob = (fvg_dir == 1 and c1 < o1) or (fvg_dir == -1 and c1 > o1)
        has_recent_sweep = (
            self._last_sweep_dir == fvg_dir and (self._bar_idx - self._last_sweep_bar) <= 3
        )
        confluence_score = 10.0 if (has_ob or has_recent_sweep) else 0.0

        return gap_score + body_score + zone_score + confluence_score

    def _update_fvgs(self, high: float, low: float, atr_val: float, prev_hi: float, prev_lo: float) -> None:
        h1, l1 = float(self.data.high[-2]), float(self.data.low[-2])
        o2, c2 = float(self.data.open[-1]), float(self.data.close[-1])
        min_gap = atr_val * float(self.param("min_gap_atr"))
        if low > h1 and (low - h1) >= min_gap and c2 > o2:
            static_score = self._score_fvg_static(1, low, h1, atr_val, prev_hi, prev_lo)
            self._fvgs.append([1, low, h1, self._bar_idx, False, static_score])
        elif high < l1 and (l1 - high) >= min_gap and c2 < o2:
            static_score = self._score_fvg_static(-1, l1, high, atr_val, prev_hi, prev_lo)
            self._fvgs.append([-1, l1, high, self._bar_idx, False, static_score])

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        self._bar_idx += 1
        atr_val = float(self.atr[0])
        if atr_val <= 0 or len(self.data) < 5:
            return

        high = float(self.data.high[0])
        low = float(self.data.low[0])
        close = float(self.data.close[0])
        open_px = float(self.data.open[0])

        pos = self.get_position()
        pos_sign = 1 if pos > 0 else (-1 if pos < 0 else 0)
        if pos_sign != self._last_pos_sign:
            self._entry_px = float(self.position.price) if pos_sign != 0 else 0.0
            self._peak = close
            self._trough = close
            self._last_pos_sign = pos_sign

        if self._manage_exit(pos_sign, high, low, close, atr_val):
            return

        prev_hi = float(self.swing_hi[0])
        prev_lo = float(self.swing_lo[0])
        if low < prev_lo and close > prev_lo and close > open_px:
            self._last_sweep_dir = 1
            self._last_sweep_bar = self._bar_idx
        elif high > prev_hi and close < prev_hi and close < open_px:
            self._last_sweep_dir = -1
            self._last_sweep_bar = self._bar_idx

        use_fvg = int(self.param("use_fvg")) > 0
        if use_fvg:
            self._update_fvgs(high, low, atr_val, prev_hi, prev_lo)

        if not self._in_killzone():
            return

        ef = float(self.ema_fast[0])
        es = float(self.ema_slow[0])
        bias = 1 if (ef > es and close > es) else (-1 if (ef < es and close < es) else 0)

        risk_pct = float(self.param("risk_pct"))
        lots = self.atr_unit_size(atr_val, risk_pct) if risk_pct > 0 else int(self.param("lots"))
        sl_m = float(self.param("stop_atr"))

        if pos_sign == 0 and bias != 0:
            if bias == 1 and low < prev_lo and close > prev_lo and close > open_px:
                self._sl_px = low - sl_m * atr_val
                if self.open_long(size=lots) is not None:
                    self._peak = high
                    pos_sign = 1
            elif bias == -1 and high > prev_hi and close < prev_hi and close < open_px:
                self._sl_px = high + sl_m * atr_val
                if self.open_short(size=lots) is not None:
                    self._trough = low
                    pos_sign = -1

        if not use_fvg:
            return

        max_age = int(self.param("fvg_max_age"))
        min_score = float(self.param("min_fvg_score"))
        active: list[list[float | int | bool]] = []
        for zone in self._fvgs:
            z_dir, z_top, z_bot, z_idx, z_used, z_static = (
                int(zone[0]),
                float(zone[1]),
                float(zone[2]),
                int(zone[3]),
                bool(zone[4]),
                float(zone[5]),
            )
            age = self._bar_idx - z_idx
            if z_used or age > max_age:
                continue
            if (z_dir == 1 and close < z_bot) or (z_dir == -1 and close > z_top):
                continue
            if age >= 1 and pos_sign == 0 and z_dir == bias:
                # 4. EMA trend alignment (20) + 5. Freshness decay (0-15)
                trend_score = 20.0
                freshness_score = max(0.0, 1.0 - age / max(1, max_age)) * 15.0
                total_score = z_static + trend_score + freshness_score
                if total_score >= min_score:
                    if z_dir == 1 and low <= z_top and close >= z_bot and close > open_px:
                        self._sl_px = min(z_bot, low) - sl_m * atr_val
                        if self.open_long(size=lots) is not None:
                            self.log(f"FVG long score={total_score:.1f}")
                            self._peak = high
                            zone[4] = True
                            pos_sign = 1
                    elif z_dir == -1 and high >= z_bot and close <= z_top and close < open_px:
                        self._sl_px = max(z_top, high) + sl_m * atr_val
                        if self.open_short(size=lots) is not None:
                            self.log(f"FVG short score={total_score:.1f}")
                            self._trough = low
                            zone[4] = True
                            pos_sign = -1
            if not bool(zone[4]):
                active.append(zone)
        self._fvgs = active
