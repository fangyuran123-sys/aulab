"""Dual Moving Average trend strategy with ATR dynamic stop-loss."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class DualMaAtrStrategy(BaseGoldStrategy):
    strategy_id = "builtin_dual_ma_atr"
    strategy_name = "双均线趋势 + ATR 止损"
    category = "趋势跟踪"
    description = "快慢均线金叉做多、死叉做空，并配合 ATR 动态止损控制单笔回撤。"
    default_timeframe = "15m"
    param_specs = (
        ParamSpec(name="fast_period", label="快线周期", type="int", default=10, min=2, max=100, step=1),
        ParamSpec(name="slow_period", label="慢线周期", type="int", default=30, min=5, max=300, step=1),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60, step=1),
        ParamSpec(name="atr_stop_mult", label="ATR 止损倍数", type="float", default=2.5, min=0.5, max=8.0, step=0.5),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        fast = bt.indicators.EMA(self.data.close, period=int(self.param("fast_period")))
        slow = bt.indicators.EMA(self.data.close, period=int(self.param("slow_period")))
        self.crossover = bt.indicators.CrossOver(fast, slow)
        self.set_risk_rules(
            atr_stop_mult=float(self.param("atr_stop_mult")),
            atr_period=int(self.param("atr_period")),
        )

    def on_bar(self) -> None:
        lots = int(self.param("lots"))
        if self.crossover[0] > 0 and self.get_position() <= 0:
            self.open_long(size=lots)
        elif self.crossover[0] < 0 and self.get_position() >= 0:
            self.open_short(size=lots)
