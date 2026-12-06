"""Chande Qstick(10) 实体动能趋势 — 零 Donchian 纯 OHLC 开放式实体承诺 + IAR 逆波动分位定仓 + 5L/5S 收盘吊灯。

源自 Tushar Chande (1994)《The New Technical Trader》：
1. 以 10 根小时 K 线净实体均值除以 Wilder ATR(14) 衡量机构开收盘单边承诺强度（|Qstick/ATR| > 0.25）；
2. 仅需当前收盘突破前一根高/低点并与 SMA(48) 方向一致，彻底摆脱 Donchian 通道与 EMA(200) 依赖；
3. 采用 IAR 逆 ATR 分位定仓（低波放量 0.375%、高波收敛 0.125%）+ 每交易日最多入场 1 次 + 对称 5.0 ATR 收盘吊灯。
"""

from datetime import date
from math import isfinite

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec


class ChandeQstickTrendStrategy(BaseGoldStrategy):
    strategy_id = "builtin_chande_qstick_trend"
    strategy_name = "Chande Qstick 实体动能趋势"
    category = "趋势跟踪"
    description = (
        "零 Donchian 纯 OHLC 实体动能策略：以 10 周期 Chande Qstick / ATR(14) > 0.25 捕捉单边开收盘承诺，"
        "配合前 Bar 破位与 SMA(48) 趋势确认、每交易日限 1 笔与 IAR 逆波动分位定仓及 5L/5S 对称收盘吊灯。"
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
            # 仅以成交 Bar 收盘价起算吊灯极值，保持严格因果。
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
        return direction if direction * self.qstick(atr) > 0.25 else 0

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
