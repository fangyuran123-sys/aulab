"""KAMA direction with a long-horizon regime filter and ATR-budgeted sizing."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class AdaptiveRegimeTrendStrategy(BaseGoldStrategy):
    strategy_id = "builtin_adaptive_regime_trend"
    strategy_name = "KAMA 自适应趋势 + 宏观过滤"
    category = "趋势跟踪"
    description = (
        "用 Kaufman 自适应均线变化超过其滚动标准差阈值判定趋势方向，再以 EMA(200) 过滤宏观状态；"
        "使用 ATR 吊灯出场和按 ATR 风险预算计算仓位，避免固定手数随波动变化而失真。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="period", label="KAMA 与过滤窗口", type="int", default=15, min=2, max=200),
        ParamSpec(name="filter_mult", label="标准差过滤倍数", type="float", default=0.3, min=0, max=5, step=0.05),
        ParamSpec(name="macro_ema", label="宏观趋势 EMA", type="int", default=200, min=50, max=300, step=10),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=15, min=2, max=100),
        ParamSpec(name="stop_mult", label="吊灯止损 ATR 倍数", type="float", default=4.0, min=0.5, max=10, step=0.25),
        ParamSpec(name="reentry_bars", label="重入冷却根数", type="int", default=20, min=0, max=200),
        ParamSpec(name="risk_pct", label="每 ATR 权益风险(%)", type="float", default=0.25, min=0.05, max=1.0, step=0.05),
    )

    def on_init(self) -> None:
        period = int(self.param("period"))
        close = self.data.close
        path = bt.ind.SumN(abs(close - close(-1)), period=period)
        efficiency = bt.DivByZero(abs(close - close(-period)), path, zero=0.0)
        slow = 2 / 31
        alpha = (slow + efficiency * (2 / 3 - slow)) ** 2
        kama = bt.ind.ExponentialSmoothingDynamic(close, period=period, alpha=alpha)
        self.change = kama - kama(-1)
        self.threshold = bt.ind.StdDev(kama, period=period) * float(self.param("filter_mult"))
        self.macro = bt.ind.EMA(close, period=int(self.param("macro_ema")))
        self.atr = bt.ind.ATR(self.data, period=int(self.param("atr_period")))

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        direction = 0
        close = float(self.data.close[0])
        macro = float(self.macro[0])
        if self.change[0] > self.threshold[0] and close > macro:
            direction = 1
        elif self.change[0] < -self.threshold[0] and close < macro:
            direction = -1
        atr = float(self.atr[0])
        lots = self.atr_unit_size(atr, float(self.param("risk_pct")))
        self.trade_chandelier_signal(
            direction,
            lots,
            atr * float(self.param("stop_mult")),
            int(self.param("reentry_bars")),
        )
