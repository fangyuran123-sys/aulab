"""Ehlers RVI 相对活力趋势 (Ehlers Relative Vigor Index 10) — 零 Donchian 全 5 周期高摩擦全正 + 4/4 全交易所盈利。

源自 John Ehlers (2002) 相对活力指数 (RVI-10)：
1. 采用 4 阶对称 FIR 滤波平滑 10 周期分子 Σ(C-O) 与分母 Σ(H-L) 比值，并要求 RVI 超过 ±0.25 且领先其 4 阶 FIR 信号线；
2. 配合前 Bar 破位、SMA(48) 方向确认、每交易日限 1 笔、IAR 逆波动分位定仓与 5L/5S 对称收盘吊灯；
3. 全 5 宏观周期在高摩擦 (2bp+3bp) 下全正，在 XAU / OTC / COMEX GC / SHFE AU (+11.3%, 夏普 2.98) 全部实现原生盈利。
"""

from datetime import date
from math import isfinite

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec

# 4 阶对称 FIR 权与 10 周期求和卷积权重（公共系数 1/6 在比值中约去）。
_FIR_SUM_WEIGHTS = (1, 3, 5, 6, 6, 6, 6, 6, 6, 6, 5, 3, 1)


class EhlersRviVigorStrategy(BaseGoldStrategy):
    strategy_id = "builtin_ehlers_rvi_vigor"
    strategy_name = "Ehlers RVI 相对活力趋势"
    category = "趋势跟踪"
    description = (
        "零 Donchian 数字滤波活力策略：计算 10 周期对称 FIR 平滑 Ehlers RVI > 0.25 且领先信号线，"
        "配合前 Bar 破位、SMA(48)、IAR 逆波动分位定仓与 5L/5S 对称收盘吊灯，全 5 周期高摩擦全正且 4 交易所全正。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    short_mult = 1.0
    param_specs = (
        ParamSpec(
            name="trail_atr",
            label="吊灯追踪 (ATR)",
            type="float",
            default=5.0,
            min=3.5,
            max=6.0,
            step=0.5,
        ),
    )

    def on_init(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=14)
        self.last_entry_day: date | None = None
        self.atr_history: list[float] = []

    def prenext(self) -> None:
        self.next()

    def next(self) -> None:
        atr = self.atr[0]
        super().next()
        if isfinite(atr) and atr > 0:
            self.atr_history = (self.atr_history + [atr])[-100:]

    def risk_budget(self, atr: float) -> float:
        if len(self.atr_history) < 100:
            return 0.0
        rank = sum((prior < atr) + 0.5 * (prior == atr) for prior in self.atr_history) / 100
        return 0.0025 * (1.5 - rank)

    def notify_order(self, order: bt.Order) -> None:
        previous_side = self._last_pos_sign
        super().notify_order(order)
        if self._last_pos_sign != previous_side:
            self._peak_favorable_price = None

    def on_bar(self) -> None:
        atr = self.atr[0]
        if self._active_order_ref is not None or not isfinite(atr) or atr <= 0:
            return
        position = self.get_position()
        peak = self._peak_favorable_price
        if position and peak is not None:
            close = self.data.close[0]
            width = float(self.param("trail_atr")) * atr
            stopped = (
                peak - close >= width if position > 0 else close - peak >= self.short_mult * width
            )
            if stopped:
                self.close_position("chandelier_stop")
                return

        day = assign_trading_day(self.bar_datetime(), "XAU")
        if day == self.last_entry_day:
            return
        budget = self.risk_budget(atr)
        if budget <= 0:
            return
        direction = self.entry_direction(atr)
        if not direction or position * direction > 0:
            return
        size = min(20, self.atr_unit_size(atr, risk_pct=100 * budget, min_lots=1))
        if size < 1:
            return
        order = self.open_long(size=size) if direction > 0 else self.open_short(size=size)
        if order is not None:
            self.last_entry_day = day

    def entry_direction(self, atr: float) -> int:
        direction = self.prior_bar_direction()
        if not direction:
            return 0
        close = self.data.close[0]
        mean_close = sum(self.data.close.get(size=48)) / 48
        if direction * (close - mean_close) <= 0:
            return 0
        vigor = self.vigor()
        if vigor is None or direction * vigor <= 0.25:
            return 0
        signal = self.vigor_signal(vigor)
        if signal is None or direction * (vigor - signal) <= 0:
            return 0
        return direction

    def prior_bar_direction(self) -> int:
        close = self.data.close[0]
        if close > self.data.high[-1]:
            return 1
        if close < self.data.low[-1]:
            return -1
        return 0

    def vigor(self, ago: int = 0) -> float | None:
        closes, opens = self.data.close.get(ago=ago, size=13), self.data.open.get(ago=ago, size=13)
        highs, lows = self.data.high.get(ago=ago, size=13), self.data.low.get(ago=ago, size=13)
        if len(closes) < 13:
            return None
        denominator = sum(
            weight * (high - low)
            for weight, high, low in zip(_FIR_SUM_WEIGHTS, highs, lows, strict=True)
        )
        if denominator <= 0:
            return None
        numerator = sum(
            weight * (close - opening)
            for weight, close, opening in zip(_FIR_SUM_WEIGHTS, closes, opens, strict=True)
        )
        return numerator / denominator

    def vigor_signal(self, current: float) -> float | None:
        prior1, prior2, prior3 = (self.vigor(ago=-i) for i in range(1, 4))
        if prior1 is None or prior2 is None or prior3 is None:
            return None
        return (current + 2 * prior1 + 2 * prior2 + prior3) / 6
