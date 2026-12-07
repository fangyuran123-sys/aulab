"""冷静波动 L1 滚动中位数交叉(12/48) + SuperTrend(14, 4.5) — W159 极低相关正交主力。

核心逻辑：
1. 以非参数顺序统计量 L1 滚动中位数 Median(12) 穿越 Median(48) 替代均值，天然免疫单根异常毛刺；
2. 仅在冷静波动期（ATR(14) <= 前 60 根中位数）且收盘位于快中位数外侧 + CLV(6) 同向确认时入场；
3. 全 62 内置库最高相关仅 0.353（与 W133 仅 +0.107），同步抬升因果 P1/P2 与 H1-Wave3-Apex-Med。
"""


from datetime import date
from math import isfinite
from statistics import median

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec
from aulab.strategies.builtin.supertrend_iar_trend import _supertrend_step


class _WideSupertrend(bt.Indicator):
    lines = ("direction", "flip")
    params = (("multiplier", 4.5),)

    def __init__(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=14)

    def _basic_bands(self) -> tuple[float, float]:
        hl2 = (self.data.high[0] + self.data.low[0]) / 2.0
        width = self.p.multiplier * self.atr[0]
        return hl2 + width, hl2 - width

    def nextstart(self) -> None:
        self.upper, self.lower = self._basic_bands()
        self.lines.direction[0], self.lines.flip[0] = -1, 0

    def next(self) -> None:
        previous = int(self.lines.direction[-1])
        direction, self.upper, self.lower = _supertrend_step(
            previous,
            self.upper,
            self.lower,
            self.data.close[-1],
            self.data.close[0],
            *self._basic_bands(),
        )
        self.lines.direction[0] = direction
        self.lines.flip[0] = direction if direction != previous else 0


def _clv_sum6(data: bt.DataSeries) -> float:
    return sum(
        (2.0 * data.close[i] - data.high[i] - data.low[i]) / (data.high[i] - data.low[i])
        for i in range(-5, 1)
        if data.high[i] > data.low[i]
    )


class CalmL1MedianStStrategy(BaseGoldStrategy):
    strategy_id = "builtin_calm_l1_median_st"
    strategy_name = "冷静波动 L1中位数交叉 SuperTrend"
    category = "状态切换"
    description = (
        "W159 非参数顺序统计量主力：以抗极值 L1 滚动中位数 Median(12)/Median(48) 交叉配合 CLV(6) 确认，"
        "受冷静波动门控（ATR(14) <= 前 60 根中位数）保护，宽 SuperTrend(14, 4.5) 离场，相关性极低（max |r|=0.353）。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    param_specs = (
        ParamSpec(
            name="st_mult",
            label="SuperTrend ATR 倍数",
            type="float",
            default=4.5,
            min=3.0,
            max=5.5,
            step=0.5,
        ),
    )

    def on_init(self) -> None:
        self.st = _WideSupertrend(self.data, multiplier=float(self.param("st_mult")))
        self.atr = self.st.atr
        self.atr_history: list[float] = []
        self.last_entry_day: date | None = None

    def prenext(self) -> None:
        self.next()

    def next(self) -> None:
        super().next()
        atr = self.atr[0]
        if len(self.data) > 14 and isfinite(atr) and atr > 0:
            self.atr_history = (self.atr_history + [float(atr)])[-100:]

    def _median_cross(self) -> int:
        fast = median(self.data.close.get(ago=0, size=12))
        slow = median(self.data.close.get(ago=0, size=48))
        prior_fast = median(self.data.close.get(ago=-1, size=12))
        prior_slow = median(self.data.close.get(ago=-1, size=48))
        close = float(self.data.close[0])
        pressure = _clv_sum6(self.data)
        if prior_fast <= prior_slow and fast > slow and close > fast and pressure > 0:
            return 1
        if prior_fast >= prior_slow and fast < slow and close < fast and pressure < 0:
            return -1
        return 0

    def on_bar(self) -> None:
        if self._active_order_ref is not None:
            return
        position = self.get_position()
        if position:
            side = 1 if position > 0 else -1
            if int(self.st.flip[0]) == -side:
                self.close_position("supertrend_flip")
            return
        atr = self.atr[0]
        if len(self.atr_history) < 100 or not (isfinite(atr) and atr > 0):
            return
        day = assign_trading_day(self.bar_datetime(), self._instrument)
        if self.last_entry_day == day:
            return
        prior_60 = self.atr.get(ago=-1, size=60)
        if len(prior_60) < 60 or float(atr) > median(prior_60):
            return
        side = self._median_cross()
        if not side:
            return
        rank = (
            sum((prior < atr) + 0.5 * (prior == atr) for prior in self.atr_history) / 100.0
        )
        lots = min(20, self.atr_unit_size(float(atr), risk_pct=0.25 * (1.5 - rank), min_lots=1))
        if lots < 1:
            return
        order = self.open_long(size=lots) if side > 0 else self.open_short(size=lots)
        if order is not None:
            self.last_entry_day = day
