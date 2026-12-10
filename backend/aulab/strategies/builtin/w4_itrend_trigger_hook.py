"""ITrend trigger slope reverses toward the trendline with price clearing the last Bar in the same direction."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy
from aulab.strategies.builtin._mtf_sealer import BucketSealer, MacroBar, Wilder, signed


class ITrend:
    def __init__(self):
        self.history = []

    def update(self, bars: list[MacroBar]):
        if len(bars) < 3:
            return None
        p0, p1, p2 = [(b.high + b.low) / 2 for b in reversed(bars[-3:])]
        alpha = 0.07
        if len(bars) <= 7:
            trend = (p0 + 2 * p1 + p2) / 4
        else:
            trend = (alpha - alpha**2 / 4) * p0 + alpha**2 / 2 * p1
            trend -= (alpha - 3 * alpha**2 / 4) * p2
            trend += 2 * (1 - alpha) * self.history[-1] - (1 - alpha) ** 2 * self.history[-2]
        trigger = 2 * trend - self.history[-2] if len(self.history) >= 2 else trend
        self.history = (self.history + [trend])[-2:]
        return trend, trigger


class DspStrategy(BaseGoldStrategy):
    strategy_id = "builtin_w4_s12_itrend_trigger_hook"
    strategy_name = "Wave4 · 8H Ehlers 瞬时趋势线勾头"
    category = "趋势跟踪"
    description = "🚀 Wave4 双通道冠军（10bp Sharpe 1.106 / 30bp 0.636 · GC/AU 3×全正）：+0h 8H Ehlers Instantaneous Trendline(α=0.07) 触发线勾头贴近趋势线且收盘突破前柱，慢速 SAR 跟踪离场。"
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")

    def on_init(self) -> None:
        self.sealer = BucketSealer(self._instrument, 8) if 8 > 1 else None
        self.bars: list[MacroBar] = []
        self.seals: tuple[MacroBar, ...] = ()
        self.filter = ITrend()
        self.values: list[tuple[float, float]] = []
        self.atr = Wilder(14)
        self.fast_atr = Wilder(5)
        self.slow_atr = Wilder(20)
        self.calm = False
        self.signal_atr = self.trailing_stop = self.extreme = self.acceleration = 0.0

    def next(self) -> None:
        data = self.data
        stamp = self.bar_datetime()
        args = tuple(float(line[0]) for line in (data.open, data.high, data.low, data.close))
        self.seals = (
            self.sealer.push(stamp, *args)
            if self.sealer is not None
            else (MacroBar(stamp, stamp.date(), *args),)
        )
        super().next()
        self._consume(trade=False)

    def on_bar(self) -> None:
        self._consume(trade=True)

    def _consume(self, trade: bool) -> None:
        for bar in self.seals:
            prior = self.bars[-1] if self.bars else bar
            tr = max(bar.high, prior.close) - min(bar.low, prior.close)
            for smoother in (self.atr, self.fast_atr, self.slow_atr):
                smoother.update(tr)
            calm = self.calm
            self.calm = (
                self.slow_atr.value is not None and self.fast_atr.value < self.slow_atr.value
            )
            self.bars = (self.bars + [bar])[-96:]
            value = self.filter.update(self.bars)
            if value is None:
                continue
            self.values = (self.values + [value])[-4:]
            if (
                not trade
                or self._active_order_ref is not None
                or len(self.bars) < 32
                or len(self.values) < 4
            ):
                continue
            side = signed(self.get_position())
            if side:
                if self._exit(side):
                    self.close_position("slow")
            elif direction := self._entry(calm):
                self._open(direction)
        self.seals = ()

    def _open(self, direction: int) -> None:
        atr = self.atr.value
        if atr is None or atr <= 0:
            return
        size = min(20, self.atr_unit_size(atr, risk_pct=0.5, min_lots=1))
        if size:
            enter = self.open_long if direction > 0 else self.open_short
            if enter(size=size) is not None:
                self.signal_atr = atr

    def _break(self, length: int) -> int:
        prior = self.bars[-length - 1 : -1]
        close = self.bars[-1].close
        return int(close > max(b.high for b in prior)) - int(close < min(b.low for b in prior))

    @staticmethod
    def _cross(value: float, prior: float, threshold: float = 0) -> int:
        return int(value > threshold >= prior) - int(value < -threshold <= prior)

    @staticmethod
    def _turn(now: float, previous: float, older: float) -> int:
        return int(now > previous <= older) - int(now < previous >= older)

    def _entry(self, calm: bool) -> int:
        v = self.values[-1][0]
        a = self.values[-1][1]
        b = self.values[-2][1]
        d = self.values[-3][1]
        turn = self._turn
        breakout = self._break
        s = turn(a, b, d)
        return s if s * (a - v) < 0 and s == breakout(1) else 0

    def _exit(self, side: int) -> bool:
        bar, prior = self.bars[-1], self.bars[-2]
        favorable, adverse, prev = (
            (bar.high, bar.low, prior.low) if side > 0 else (bar.low, bar.high, prior.high)
        )
        if side * (bar.close - self.trailing_stop) <= 0:
            return True
        if side * (favorable - self.extreme) > 0:
            self.extreme = favorable
            self.acceleration = min(0.1, self.acceleration + 0.01)
        projected = self.trailing_stop + self.acceleration * (self.extreme - self.trailing_stop)
        self.trailing_stop = side * min(side * projected, side * adverse, side * prev)
        return False

    def notify_order(self, order: bt.Order) -> None:
        prior = self._last_pos_sign
        super().notify_order(order)
        side = self._last_pos_sign
        if side and side != prior:
            self.extreme = float(order.executed.price)
            self.trailing_stop = self.extreme - side * 3.0 * self.signal_atr
            self.acceleration = 0.01
