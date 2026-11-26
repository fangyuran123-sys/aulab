"""Dual Moving Average trend strategy with ATR Chandelier trailing exit and breakeven lock."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class DualMaChandelierStrategy(BaseGoldStrategy):
    strategy_id = "builtin_dual_ma_chandelier"
    strategy_name = "双均线 + ATR 吊灯止盈"
    category = "趋势跟踪"
    description = (
        "均线交叉入场，支持长周期均线过滤与保本止损，并用持仓期最高/最低点回撤 N 倍 ATR（吊灯止盈）主动锁定浮盈。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="fast_period", label="快线周期", type="int", default=20, min=2, max=100, step=1),
        ParamSpec(name="slow_period", label="慢线周期", type="int", default=60, min=5, max=300, step=1),
        ParamSpec(name="trend_filter_period", label="大趋势过滤周期(0禁用)", type="int", default=120, min=0, max=500, step=10),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60, step=1),
        ParamSpec(name="chandelier_mult", label="吊灯回撤 ATR 倍数", type="float", default=2.5, min=0.5, max=8.0, step=0.25),
        ParamSpec(name="breakeven_atr", label="保本触发 ATR 倍数(0禁用)", type="float", default=1.5, min=0.0, max=6.0, step=0.25),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        fast = bt.indicators.EMA(self.data.close, period=int(self.param("fast_period")))
        slow = bt.indicators.EMA(self.data.close, period=int(self.param("slow_period")))
        self.crossover = bt.indicators.CrossOver(fast, slow)
        self.atr = bt.indicators.ATR(self.data, period=int(self.param("atr_period")))
        filter_period = int(self.param("trend_filter_period"))
        self.trend_ema = bt.indicators.EMA(self.data.close, period=filter_period) if filter_period > 0 else None
        self._trail_anchor: float | None = None
        self._last_pos_sign: int = 0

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

        if pos > 0:
            entry_px = float(self.position.price)
            self._trail_anchor = max(self._trail_anchor or entry_px, high_px)
            stop_px = self._trail_anchor - atr_val * mult
            if be_atr > 0 and (self._trail_anchor - entry_px) >= atr_val * be_atr:
                stop_px = max(stop_px, entry_px)
            if close_px <= stop_px:
                self.close_position(f"chandelier_long_exit @ {stop_px:.2f}")
                return
        elif pos < 0:
            entry_px = float(self.position.price)
            self._trail_anchor = min(self._trail_anchor or entry_px, low_px)
            stop_px = self._trail_anchor + atr_val * mult
            if be_atr > 0 and (entry_px - self._trail_anchor) >= atr_val * be_atr:
                stop_px = min(stop_px, entry_px)
            if close_px >= stop_px:
                self.close_position(f"chandelier_short_exit @ {stop_px:.2f}")
                return

        lots = int(self.param("lots"))
        allow_long = self.trend_ema is None or close_px >= float(self.trend_ema[0])
        allow_short = self.trend_ema is None or close_px <= float(self.trend_ema[0])

        if self.crossover[0] > 0 and pos <= 0 and allow_long:
            self.open_long(size=lots)
        elif self.crossover[0] < 0 and pos >= 0 and allow_short:
            self.open_short(size=lots)
