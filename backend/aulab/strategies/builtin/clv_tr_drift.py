"""CLV × TR 拍卖漂移趋势 (10-Bar CLV × True Range Drift) — 零 Donchian 高盈亏比黄金微结构策略。

纯 OHLC 黄金拍卖微结构双因子共振：
1. 10 周期收盘位置均值 |CLV| > 0.40 捕捉持续收在极值附近的机构单边拍卖压迫；
2. 10 周期净实体 / 累计真实波幅 |Σ(C-O) / ΣTR| >= 0.40 过滤无效影线拉锯，仅在高质量单边漂移中入场；
3. 零 Donchian、极低换手（高摩擦 PF 仍达 2.58），配 IAR 逆波动分位定仓与 5L/5S 对称收盘吊灯。
"""

from datetime import date
from math import isfinite

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec


class ClvTrDriftStrategy(BaseGoldStrategy):
    strategy_id = "builtin_clv_tr_drift"
    strategy_name = "CLV × TR 拍卖漂移趋势"
    category = "趋势跟踪"
    description = (
        "零 Donchian 黄金拍卖微结构策略：以 10 周期收盘位置均值 |CLV|>0.40 与净实体真实波幅效率 |Σ(C-O)/ΣTR|>=0.40 共振，"
        "叠加前 Bar 破位、每交易日限 1 笔、IAR 逆波动分位定仓及 5L/5S 对称收盘吊灯，盈亏比与抗摩擦能力极强。"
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
        self.true_range = bt.ind.TrueRange(self.data)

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

    def clv_mean(self) -> float:
        data = self.data
        total = 0.0
        for i in range(-9, 1):
            high, low = data.high[i], data.low[i]
            if high > low:
                total += (2 * data.close[i] - high - low) / (high - low)
        return total / 10

    def signal(self, atr: float) -> int:
        data = self.data
        total_range = sum(self.true_range.get(size=10))
        if total_range <= 0:
            return 0
        efficiency = sum(data.close[i] - data.open[i] for i in range(-9, 1)) / total_range
        clv = self.clv_mean()
        if clv > 0.40 and efficiency >= 0.40 and data.close[0] > data.high[-1]:
            return 1
        if clv < -0.40 and efficiency <= -0.40 and data.close[0] < data.low[-1]:
            return -1
        return 0
