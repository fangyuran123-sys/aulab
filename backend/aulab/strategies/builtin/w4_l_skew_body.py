"""Signed L-skewness of 20 log bar bodies, aligned with their median."""

import numpy as np

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy
from aulab.strategies.builtin._mtf_sealer import BucketSealer, MacroBar, Wilder, signed


class LSkewBodyStrategy(BaseGoldStrategy):
    strategy_id = "builtin_w4_s2_l_skew_body"
    strategy_name = "Wave4 · 6H 实体 L-偏度非参数突破"
    category = "状态切换"
    description = (
        "🧩 Wave4 非参数统计冠军（6/7 年正含 2021/2022/2023 全正 · 10bp 0.686 / 30bp 0.477）："
        "+0h 6H 对近 20 根对数实体计算 Hosking L-偏度 τ3 与中位数同向共振，SuperTrend 离场。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    macro_hours = 6

    def on_init(self) -> None:
        self.sealer = (
            BucketSealer(self._instrument, self.macro_hours)
            if self.macro_hours > 1
            else None
        )
        self.bars: list[MacroBar] = []
        self.seals: tuple[MacroBar, ...] = ()
        self.atr = Wilder(10)
        self.upper = self.lower = 0.0
        self.trend = 0

    def next(self) -> None:
        stamp = self.bar_datetime()
        data = self.data
        ohlc = tuple(
            float(line[0]) for line in (data.open, data.high, data.low, data.close)
        )
        if self.sealer is None:
            self.seals = (
                MacroBar(stamp, assign_trading_day(stamp, self._instrument), *ohlc),
            )
        else:
            self.seals = self.sealer.push(stamp, *ohlc)
        super().next()
        # BaseGoldStrategy skips trading before the requested start but the factor still warms up.
        for bar in self.seals:
            self._observe(bar)

    def _observe(self, bar: MacroBar) -> None:
        prior_close = self.bars[-1].close if self.bars else bar.opening
        self.bars = (self.bars + [bar])[-20:]
        self.atr.update(max(bar.high, prior_close) - min(bar.low, prior_close))
        atr = self.atr.value
        if atr is None:
            return
        mid = (bar.high + bar.low) / 2
        upper, lower = mid + 3 * atr, mid - 3 * atr
        self.upper = (
            upper
            if prior_close > self.upper or not self.trend
            else min(upper, self.upper)
        )
        self.lower = (
            lower
            if prior_close < self.lower or not self.trend
            else max(lower, self.lower)
        )
        if not self.trend:
            self.trend = signed(bar.close - mid) or 1
        elif self.trend > 0 and bar.close < self.lower:
            self.trend = -1
        elif self.trend < 0 and bar.close > self.upper:
            self.trend = 1

    def on_bar(self) -> None:
        if not self.seals:
            return
        for bar in self.seals:
            self._observe(bar)
        self.seals = ()
        if self._active_order_ref is not None or len(self.bars) < 20:
            return
        pos = self.get_position()
        if pos:
            if pos * self.trend < 0:
                self.close_position("supertrend_reversal")
            return

        bar, prior = self.bars[-1], self.bars[-2]
        side = int(bar.close > prior.high) - int(bar.close < prior.low)
        if not side or side != self.trend or not self._qualifies(side):
            return
        atr = self.atr.value
        if atr is not None and atr > 0:
            size = min(20, self.atr_unit_size(atr, risk_pct=0.5))
            if size:
                enter = self.open_long if side > 0 else self.open_short
                enter(size=size)

    def _qualifies(self, side: int) -> bool:
        sample = np.sort(np.log([bar.close / bar.opening for bar in self.bars]))
        n = len(sample)
        k = np.arange(n)
        b0 = sample.mean()
        b1 = np.dot(sample, k / (n - 1)) / n
        b2 = np.dot(sample, k * (k - 1) / ((n - 1) * (n - 2))) / n
        l2, l3 = 2 * b1 - b0, 6 * b2 - 6 * b1 + b0
        return l2 > 0 and side * l3 / l2 > 0 and side * np.median(sample) > 0
