"""Bollinger Bands mean-reversion strategy for range-bound gold regimes."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class BollingerReversionStrategy(BaseGoldStrategy):
    strategy_id = "builtin_bollinger_reversion"
    strategy_name = "布林带均值回归"
    category = "均值回归"
    description = "价格跌破下轨做多、突破上轨做空，回归中轨或触发固定止盈止损时平仓。"
    default_timeframe = "15m"
    param_specs = (
        ParamSpec(name="period", label="布林周期", type="int", default=20, min=5, max=120, step=1),
        ParamSpec(name="devfactor", label="标准差倍数", type="float", default=2.0, min=1.0, max=4.0, step=0.1),
        ParamSpec(name="stop_loss_pct", label="止损比例", type="float", default=0.015, min=0.002, max=0.1, step=0.001),
        ParamSpec(name="take_profit_pct", label="止盈比例", type="float", default=0.025, min=0.002, max=0.2, step=0.001),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        self.boll = bt.indicators.BollingerBands(
            self.data.close,
            period=int(self.param("period")),
            devfactor=float(self.param("devfactor")),
        )
        self.set_risk_rules(
            stop_loss_pct=float(self.param("stop_loss_pct")),
            take_profit_pct=float(self.param("take_profit_pct")),
        )

    def on_bar(self) -> None:
        pos = self.get_position()
        price = float(self.data.close[0])
        lots = int(self.param("lots"))
        if pos == 0:
            if price < float(self.boll.lines.bot[0]):
                self.open_long(size=lots)
            elif price > float(self.boll.lines.top[0]):
                self.open_short(size=lots)
        elif pos > 0 and price >= float(self.boll.lines.mid[0]):
            self.close_position("reverted to mid")
        elif pos < 0 and price <= float(self.boll.lines.mid[0]):
            self.close_position("reverted to mid")
