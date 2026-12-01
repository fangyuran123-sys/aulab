"""Donchian breakout with volatility-sized units and pyramiding."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class TurtleBreakoutStrategy(BaseGoldStrategy):
    strategy_id = "builtin_turtle_breakout"
    strategy_name = "海龟唐奇安突破 + ATR 金字塔加仓"
    category = "趋势跟踪"
    description = (
        "收盘突破前期高低点时入场，用权益、ATR 和合约乘数确定每层手数。"
        "每轮持仓沿用首笔信号的 ATR 和手数，从最近成交价顺势加仓；"
        "触及反向短通道或 ATR 止损时全部平仓。"
    )
    default_timeframe = "1d"
    param_specs = (
        ParamSpec(name="entry_period", label="入场通道周期", type="int", default=20, min=2, max=200),
        ParamSpec(name="exit_period", label="出场通道周期", type="int", default=10, min=2, max=100),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=20, min=2, max=100),
        ParamSpec(name="risk_pct", label="每层每 ATR 权益占比（%）", type="float", default=1, min=0.05, max=5, step=0.05),
        ParamSpec(name="add_step", label="加仓间隔（ATR）", type="float", default=0.5, min=0.1, max=5, step=0.1),
        ParamSpec(name="max_units", label="最多层数（含首仓）", type="int", default=4, min=1, max=10),
        ParamSpec(name="stop_mult", label="最近成交价止损（ATR）", type="float", default=2, min=0.25, max=10, step=0.25),
        ParamSpec(name="min_lots", label="最低保底手数(0=严格风控)", type="int", default=0, min=0, max=20),
    )

    def on_init(self) -> None:
        entry = int(self.param("entry_period"))
        exit_period = int(self.param("exit_period"))
        high, low = self.data.high(-1), self.data.low(-1)
        self.entry_high = bt.ind.Highest(high, period=entry)
        self.entry_low = bt.ind.Lowest(low, period=entry)
        self.exit_high = bt.ind.Highest(high, period=exit_period)
        self.exit_low = bt.ind.Lowest(low, period=exit_period)
        self.atr = bt.ind.ATR(self.data, period=int(self.param("atr_period")))
        self.entry_atr = 0.0
        self.unit_size = 0

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        position = self.get_position()
        close = self.data.close[0]
        if not position:
            if close > self.entry_high[0]:
                enter = self.open_long
            elif close < self.entry_low[0]:
                enter = self.open_short
            else:
                return
            self.entry_atr = self.atr[0]
            self.unit_size = self.atr_unit_size(
                self.entry_atr, self.param("risk_pct"), min_lots=int(self.param("min_lots"))
            )
            if self.unit_size:
                enter(size=self.unit_size)
            return

        is_long = position > 0
        max_size = self.unit_size * self.param("max_units")
        move = (close - self.executions[-1].price) * (1 if is_long else -1)
        if move <= -self.entry_atr * self.param("stop_mult"):
            self.close_position("turtle_atr_stop")
        elif (is_long and close <= self.exit_low[0]) or (not is_long and close >= self.exit_high[0]):
            self.close_position("turtle_channel_exit")
        elif abs(position) < max_size and move >= self.entry_atr * self.param("add_step"):
            enter = self.open_long if is_long else self.open_short
            enter(size=self.unit_size)
