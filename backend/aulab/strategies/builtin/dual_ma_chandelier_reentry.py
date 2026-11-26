"""Dual MA trend strategy with ATR Chandelier exit, breakeven lock, and breakout re-entry."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class DualMaChandelierReentryStrategy(BaseGoldStrategy):
    strategy_id = "builtin_dual_ma_chandelier_reentry"
    strategy_name = "双均线 + ATR吊灯 + 顺势二次上车"
    category = "趋势跟踪"
    description = (
        "在吊灯止盈与保本锁的基础上增加顺势二次上车：若多/空均线排列未破坏，被洗出冷却后一旦再次突破前 N 根高低点即自动接回主趋势。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="fast_period", label="快线周期", type="int", default=20, min=2, max=100, step=1),
        ParamSpec(name="slow_period", label="慢线周期", type="int", default=60, min=5, max=300, step=1),
        ParamSpec(name="trend_filter_period", label="大趋势过滤周期(0禁用)", type="int", default=120, min=0, max=500, step=10),
        ParamSpec(name="reentry_lookback", label="二次上车突破根数", type="int", default=10, min=3, max=60, step=1),
        ParamSpec(name="cooldown_bars", label="出场后冷却柱数", type="int", default=2, min=0, max=20, step=1),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60, step=1),
        ParamSpec(name="chandelier_mult", label="吊灯回撤 ATR 倍数", type="float", default=2.5, min=0.5, max=8.0, step=0.25),
        ParamSpec(name="breakeven_atr", label="保本触发 ATR 倍数(0禁用)", type="float", default=1.5, min=0.0, max=6.0, step=0.25),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        self.fast = bt.indicators.EMA(self.data.close, period=int(self.param("fast_period")))
        self.slow = bt.indicators.EMA(self.data.close, period=int(self.param("slow_period")))
        self.crossover = bt.indicators.CrossOver(self.fast, self.slow)
        self.atr = bt.indicators.ATR(self.data, period=int(self.param("atr_period")))
        filter_period = int(self.param("trend_filter_period"))
        self.trend_ema = bt.indicators.EMA(self.data.close, period=filter_period) if filter_period > 0 else None

        lookback = int(self.param("reentry_lookback"))
        self.reentry_high = bt.indicators.Highest(self.data.high(-1), period=lookback)
        self.reentry_low = bt.indicators.Lowest(self.data.low(-1), period=lookback)

        self._trail_anchor: float | None = None
        self._last_pos_sign: int = 0
        self._cooldown: int = 0

    def on_bar(self) -> None:
        pos = self.get_position()
        pos_sign = 1 if pos > 0 else (-1 if pos < 0 else 0)
        if pos_sign != self._last_pos_sign:
            self._trail_anchor = None
            self._last_pos_sign = pos_sign

        atr_val = float(self.atr[0])
        close_px = float(self.data.close[0])
        high_px = float(self.data.high[0])
        low_px = float(self.data.low[0])
        mult = float(self.param("chandelier_mult"))
        be_atr = float(self.param("breakeven_atr"))
        cooldown_bars = int(self.param("cooldown_bars"))

        if pos > 0:
            entry_px = float(self.position.price)
            self._trail_anchor = max(self._trail_anchor or entry_px, high_px)
            stop_px = self._trail_anchor - atr_val * mult
            if be_atr > 0 and (self._trail_anchor - entry_px) >= atr_val * be_atr:
                stop_px = max(stop_px, entry_px)
            if close_px <= stop_px:
                self._cooldown = cooldown_bars
                self.close_position(f"chandelier_long_exit @ {stop_px:.2f}")
                return
        elif pos < 0:
            entry_px = float(self.position.price)
            self._trail_anchor = min(self._trail_anchor or entry_px, low_px)
            stop_px = self._trail_anchor + atr_val * mult
            if be_atr > 0 and (entry_px - self._trail_anchor) >= atr_val * be_atr:
                stop_px = min(stop_px, entry_px)
            if close_px >= stop_px:
                self._cooldown = cooldown_bars
                self.close_position(f"chandelier_short_exit @ {stop_px:.2f}")
                return

        if pos == 0 and self._cooldown > 0:
            self._cooldown -= 1
            return

        lots = int(self.param("lots"))
        allow_long = self.trend_ema is None or close_px >= float(self.trend_ema[0])
        allow_short = self.trend_ema is None or close_px <= float(self.trend_ema[0])

        # 1) Standard MA crossover entry (or reversal if holding opposite direction)
        if self.crossover[0] > 0 and pos <= 0 and allow_long:
            self.open_long(size=lots)
            return
        if self.crossover[0] < 0 and pos >= 0 and allow_short:
            self.open_short(size=lots)
            return

        # 2) Trend Re-entry when flat: regime intact + breakout of recent N-bar extreme
        if pos == 0:
            bull_regime = float(self.fast[0]) > float(self.slow[0]) and allow_long
            bear_regime = float(self.fast[0]) < float(self.slow[0]) and allow_short
            if bull_regime and close_px > float(self.reentry_high[0]):
                self.log(f"Re-entry LONG breakout > {float(self.reentry_high[0]):.2f}")
                self.open_long(size=lots)
            elif bear_regime and close_px < float(self.reentry_low[0]):
                self.log(f"Re-entry SHORT breakout < {float(self.reentry_low[0]):.2f}")
                self.open_short(size=lots)
