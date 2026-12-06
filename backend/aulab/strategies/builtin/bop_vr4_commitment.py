"""Livshin BOP × VR(4) 动能 (Balance of Power × Lo-MacKinlay VR(4)) — 零 Donchian 全 5 周期正收益策略。

结合 Igor Livshin (2001) 力量平衡指数 (BOP) 与 Lo-MacKinlay 方差比持续性检验：
1. 10 周期纯 OHLC 力量平衡均值 |(C-O)/(H-L)| > 0.30 衡量买卖双方对区间的主导控制力；
2. 叠加 48 小时方差比 VR(4) > 1.10 确认单边持续态，且当前收盘突破前 Bar 高低与 10 根前收盘（零 Donchian）；
3. 全 5 宏观周期正收益（2022 +10.84%），盈亏比 2.20，高摩擦夏普 1.026，与 Top-6 相关性 < 0.49。
"""

from datetime import date
from math import isfinite, log
from statistics import variance

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec


class BopVr4CommitmentStrategy(BaseGoldStrategy):
    strategy_id = "builtin_bop_vr4_commitment"
    strategy_name = "Livshin BOP × VR(4) 动能"
    category = "趋势跟踪"
    description = (
        "零 Donchian 力量平衡与方差比共振策略：以 10 周期 Livshin BOP > 0.30 叠加 48 小时 Lo-MacKinlay VR(4) > 1.10，"
        "配合前 Bar 与 10 期收盘动量确认、IAR 逆波动分位定仓及 5L/5S 对称收盘吊灯，2022 熊市 +10.84%。"
    )
    supported_instruments = ("XAU", "GC", "AU")
    default_timeframe = "1h"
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
        self.atr_history: list[float] = []
        self.last_entry_day: date | None = None

    def prenext(self) -> None:
        self.next()

    def next(self) -> None:
        atr = self.atr[0]
        super().next()
        if isfinite(atr) and atr > 0:
            self.atr_history.append(atr)
            if len(self.atr_history) > 100:
                del self.atr_history[0]

    def notify_order(self, order: bt.Order) -> None:
        previous_side = self._last_pos_sign
        super().notify_order(order)
        if self._last_pos_sign != previous_side:
            self._peak_favorable_price = None

    def risk_budget(self, atr: float) -> float:
        if len(self.atr_history) < 100:
            return 0.0
        rank = sum((value < atr) + 0.5 * (value == atr) for value in self.atr_history) / 100
        return 0.0025 * (1.5 - rank)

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
        risk = self.risk_budget(atr)
        if not risk:
            return
        direction = self.signal(atr)
        if not direction or position * direction > 0:
            return

        commission = self.broker.getcommissioninfo(self.data)
        equity = self.get_equity()
        margin = commission.get_margin(self.data.close[0])
        size = min(20, int(equity * risk / (atr * commission.p.mult)), int(equity * 0.95 / margin))
        if size < 1:
            return
        order = self.open_long(size=size) if direction > 0 else self.open_short(size=size)
        if order is not None:
            self.last_entry_day = day

    def bop_mean(self) -> float:
        data = self.data
        total = 0.0
        for i in range(-9, 1):
            span = data.high[i] - data.low[i]
            if span > 0:
                total += (data.close[i] - data.open[i]) / span
        return total / 10

    def signal(self, atr: float) -> int:
        data = self.data
        close = data.close[0]
        bop = self.bop_mean()
        if (
            bop > 0.30
            and close > max(data.close[-10], data.high[-1])
            and self.variance_ratio() > 1.10
        ):
            return 1
        if (
            bop < -0.30
            and close < min(data.close[-10], data.low[-1])
            and self.variance_ratio() > 1.10
        ):
            return -1
        return 0

    def variance_ratio(self) -> float:
        closes = self.data.close.get(size=49)
        if len(closes) != 49 or min(closes) <= 0:
            return 0.0
        one_bar = [
            log(current / previous)
            for previous, current in zip(closes[:-1], closes[1:], strict=True)
        ]
        variance_one = variance(one_bar)
        if variance_one <= 0:
            return 0.0
        drift = 4 * sum(one_bar) / 48
        denominator = 4 * (48 - 4 + 1) * (1 - 4 / 48)
        variance_four = (
            sum(
                (log(current / previous) - drift) ** 2
                for previous, current in zip(closes[:-4], closes[4:], strict=True)
            )
            / denominator
        )
        return variance_four / variance_one
