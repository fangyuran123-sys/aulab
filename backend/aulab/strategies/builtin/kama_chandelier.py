"""Kaufman's adaptive moving average with a volatility filter and Chandelier exit."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class KamaChandelierStrategy(BaseGoldStrategy):
    strategy_id = "builtin_kama_chandelier"
    strategy_name = "KAMA 自适应趋势 + ATR 吊灯止损"
    category = "趋势跟踪"
    description = (
        "KAMA 单根变化超过其滚动标准差的指定倍数时顺势开仓，按 ATR 定仓。"
        "从持仓最有利收盘价回撤触发吊灯止损，冷却期内须突破前期高低点才可同向重入。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="period", label="KAMA 与过滤窗口", type="int", default=15, min=2, max=200),
        ParamSpec(name="filter_mult", label="标准差过滤倍数", type="float", default=0.3, min=0, max=5, step=0.05),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=15, min=2, max=100),
        ParamSpec(name="stop_mult", label="吊灯回撤 ATR 倍数", type="float", default=4, min=0.5, max=10, step=0.25),
        ParamSpec(name="reentry_bars", label="同向重入冷却根数", type="int", default=20, min=0, max=200),
        ParamSpec(name="risk_pct", label="每 ATR 权益占比（%）", type="float", default=0.5, min=0.05, max=5, step=0.05),
        ParamSpec(name="min_lots", label="最低保底手数(0=严格风控)", type="int", default=0, min=0, max=20),
    )

    def on_init(self) -> None:
        period = int(self.param("period"))
        close = self.data.close
        path = bt.ind.SumN(abs(close - close(-1)), period=period)
        # Backtrader's built-in KAMA divides by zero on a flat price window.
        efficiency = bt.DivByZero(abs(close - close(-period)), path, zero=0.0)
        slow = 2 / 31
        alpha = (slow + efficiency * (2 / 3 - slow)) ** 2
        kama = bt.ind.ExponentialSmoothingDynamic(close, period=period, alpha=alpha)
        self.change = kama - kama(-1)
        self.threshold = bt.ind.StdDev(kama, period=period) * self.param("filter_mult")
        self.atr = bt.ind.ATR(self.data, period=int(self.param("atr_period")))

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        direction = 0
        if self.change[0] > self.threshold[0]:
            direction = 1
        elif self.change[0] < -self.threshold[0]:
            direction = -1
        lots = self.atr_unit_size(
            self.atr[0], self.param("risk_pct"), min_lots=int(self.param("min_lots"))
        )
        self.trade_chandelier_signal(
            direction, lots, self.atr[0] * self.param("stop_mult"), int(self.param("reentry_bars"))
        )
