"""Gold intraday range breakout strategy demonstrating Trading Session primitives."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class IntradayBreakoutStrategy(BaseGoldStrategy):
    strategy_id = "builtin_intraday_breakout"
    strategy_name = "黄金日内时段突破"
    category = "日内突破"
    description = "在有效交易时段内跟踪 N 根 K 线高低点突破，并于交易日收盘前自动强平不过夜。"
    default_timeframe = "5m"
    param_specs = (
        ParamSpec(name="lookback", label="突破回看根数", type="int", default=12, min=3, max=100, step=1),
        ParamSpec(name="close_before_min", label="收盘前强平(分)", type="int", default=10, min=0, max=60, step=5),
        ParamSpec(name="stop_loss_pct", label="止损比例", type="float", default=0.01, min=0.002, max=0.05, step=0.001),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        lookback = int(self.param("lookback"))
        self.highest = bt.indicators.Highest(self.data.high(-1), period=lookback)
        self.lowest = bt.indicators.Lowest(self.data.low(-1), period=lookback)
        self.set_risk_rules(stop_loss_pct=float(self.param("stop_loss_pct")))

    def on_bar(self) -> None:
        if self.is_session_close_bar(minutes_before=int(self.param("close_before_min"))):
            if self.get_position() != 0:
                self.close_position("session close flat")
            return

        if not self.in_session():
            return

        lots = int(self.param("lots"))
        close_px = float(self.data.close[0])
        if self.get_position() == 0:
            if close_px > float(self.highest[0]):
                self.open_long(size=lots)
            elif close_px < float(self.lowest[0]):
                self.open_short(size=lots)
