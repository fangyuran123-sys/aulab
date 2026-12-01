"""ATR channel breakout based on the resource strategy's simple moving average."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class KeltnerBreakoutStrategy(BaseGoldStrategy):
    strategy_id = "builtin_keltner_breakout"
    strategy_name = "Keltner / ATR 自适应通道突破"
    category = "趋势跟踪"
    description = (
        "收盘价突破均线加减 ATR 的通道时做多或做空，按固定手数交易。"
        "吊灯止损后，冷却期内须突破前期高低点才可同向重入。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="period", label="通道均线周期", type="int", default=15, min=2, max=200),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=15, min=2, max=100),
        ParamSpec(name="channel_mult", label="通道半宽 ATR 倍数", type="float", default=2, min=0.1, max=8, step=0.1),
        ParamSpec(name="stop_mult", label="吊灯回撤 ATR 倍数", type="float", default=4, min=0.5, max=10, step=0.25),
        ParamSpec(name="reentry_bars", label="同向重入冷却根数", type="int", default=10, min=0, max=200),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50),
        ParamSpec(name="risk_pct", label="每 ATR 权益占比%(0=固定手数)", type="float", default=0.0, min=0.0, max=5.0, step=0.05),
    )

    def on_init(self) -> None:
        mid = bt.ind.SMA(self.data.close, period=int(self.param("period")))
        self.atr = bt.ind.ATR(self.data, period=int(self.param("atr_period")))
        half_width = self.atr * self.param("channel_mult")
        self.upper = mid + half_width
        self.lower = mid - half_width

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        direction = 0
        if self.data.close[0] > self.upper[0]:
            direction = 1
        elif self.data.close[0] < self.lower[0]:
            direction = -1
        risk_pct = float(self.param("risk_pct"))
        lots = (
            self.atr_unit_size(self.atr[0], risk_pct)
            if risk_pct > 0
            else int(self.param("lots"))
        )
        self.trade_chandelier_signal(
            direction,
            lots,
            self.atr[0] * self.param("stop_mult"),
            int(self.param("reentry_bars")),
        )
