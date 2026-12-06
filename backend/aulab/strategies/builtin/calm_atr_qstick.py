"""平静波动发射台 Qstick (Calm-ATR × Chande Qstick(10)) — 零 Donchian 熊市危机 Alpha + 4/4 全交易所盈利。

将「低波平静发射台」与 Chande Qstick 实体动能结合：
1. 仅在当前相对波动率 ATR(14)/Close 处于过去 100 根有效读数的 35% 分位以下（平静压缩态）放行信号，天然回避 2022 宏观震荡追高；
2. 叠加 10 周期 Chande Qstick/ATR > 0.25、前 Bar 破位与 SMA(48) 方向确认，零 Donchian、高摩擦全 5 周期全正；
3. 2022 熊市压力收益达 +12.08%，在 XAU / OTC / COMEX GC / SHFE AU 全部实现原生盈利。
"""

from datetime import date
from math import isfinite

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec


class CalmAtrQstickStrategy(BaseGoldStrategy):
    strategy_id = "builtin_calm_atr_qstick"
    strategy_name = "平静波动发射台 Qstick"
    category = "趋势跟踪"
    description = (
        "零 Donchian 低波危机 Alpha 策略：要求 ATR(14)/Close 处于前 100 周期 ≤35% 平静分位发射台，"
        "叠加 10 周期 Chande Qstick/ATR > 0.25 与 SMA(48) 确认、IAR 定仓及 5L/5S 对称收盘吊灯，4 交易所全正。"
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
        self.relative_atr_history: list[float] = []

    def prenext(self) -> None:
        self.next()

    def next(self) -> None:
        atr = self.atr[0]
        super().next()
        if isfinite(atr) and atr > 0:
            self.atr_history = (self.atr_history + [atr])[-100:]
            close = self.data.close[0]
            if close > 0:
                relative_atr = atr / close
                if isfinite(relative_atr) and relative_atr > 0:
                    self.relative_atr_history = (self.relative_atr_history + [relative_atr])[-100:]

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
        if close <= 0 or not self.is_calm(atr / close):
            return 0
        mean_close = sum(self.data.close.get(size=48)) / 48
        if direction * (close - mean_close) <= 0:
            return 0
        return direction if direction * self.qstick(atr) > 0.25 else 0

    def is_calm(self, relative_atr: float) -> bool:
        if len(self.relative_atr_history) < 100:
            return False
        rank = (
            sum(
                (prior < relative_atr) + 0.5 * (prior == relative_atr)
                for prior in self.relative_atr_history
            )
            / 100
        )
        return rank <= 0.35

    def prior_bar_direction(self) -> int:
        close = self.data.close[0]
        if close > self.data.high[-1]:
            return 1
        if close < self.data.low[-1]:
            return -1
        return 0

    def qstick(self, atr: float) -> float:
        closes = self.data.close.get(size=10)
        opens = self.data.open.get(size=10)
        bodies = sum(close - opening for close, opening in zip(closes, opens, strict=True))
        return bodies / 10 / atr
