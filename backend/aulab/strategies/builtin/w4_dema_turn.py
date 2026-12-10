"""Double EMA(20) slope changes sign, confirmed by a 3-bar price breakout."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy
from aulab.strategies.builtin._mtf_sealer import BucketSealer, MacroBar, Wilder, signed


class DemaTurnStrategy(BaseGoldStrategy):
    strategy_id = "builtin_w4_s4_dema_turn"
    strategy_name = "Wave4 · 8H DEMA 双指数转向突破"
    category = "趋势跟踪"
    description = (
        "🧩 Wave4 超低相关互补（全库最大 r=0.394 / 对B组仅 0.311 · 30bp 0.340 · OTC PF 2.86）："
        "+0h 8H DEMA(20) 斜率翻转并伴随 3 柱收盘突破，锚定 Wick-SAR 离场。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")

    def on_init(self) -> None:
        self.atr = Wilder(14)
        self.bars: list[MacroBar] = []
        self.seals: tuple[MacroBar, ...] = ()
        self.dema_values = 0.0, 0.0
        self.dema_slope = 0
        self.sealer = BucketSealer(self._instrument, 8)
        self.signal_atr = self.sar = self.extreme = 0.0
        self.acceleration = 0.01

    def next(self) -> None:
        data = self.data
        stamp = self.bar_datetime()
        opening, high, low, close = (
            float(data.open[0]),
            float(data.high[0]),
            float(data.low[0]),
            float(data.close[0]),
        )
        self.seals = self.sealer.push(stamp, opening, high, low, close)
        super().next()
        # Consume warmup seals even when the SDK suppresses order submission.
        self._consume_seals(trade=False)

    def on_bar(self) -> None:
        self._consume_seals(trade=True)

    def _consume_seals(self, trade: bool) -> None:
        for bar in self.seals:
            prior = self.bars[-1] if self.bars else None
            if prior is not None:
                true_range = max(bar.high, prior.close) - min(bar.low, prior.close)
                self.atr.update(true_range)
            self.bars.append(bar)
            if len(self.bars) > 64:
                self.bars.pop(0)
            direction = self._entry_direction(bar)
            if trade and self._active_order_ref is None:
                position = signed(self.get_position())
                if position:
                    if self._exit(position, bar):
                        self.close_position("wick_sar")
                elif direction:
                    self._enter(direction)
        self.seals = ()

    def _enter(self, direction: int) -> None:
        atr = self.atr.value
        if atr is None or atr <= 0:
            return
        size = min(20, self.atr_unit_size(atr, risk_pct=0.5, min_lots=1))
        if size:
            enter = self.open_long if direction > 0 else self.open_short
            if enter(size=size) is not None:
                self.signal_atr = atr

    def _exit(self, side: int, bar: MacroBar) -> bool:
        prior = self.bars[-2]
        favorable, adverse, previous = (
            (bar.high, bar.low, prior.low)
            if side > 0
            else (bar.low, bar.high, prior.high)
        )
        if side * (adverse - self.sar) <= 0:
            return True
        if side * (favorable - self.extreme) > 0:
            self.extreme = favorable
            self.acceleration = min(0.10, self.acceleration + 0.01)
        projected = self.sar + self.acceleration * (self.extreme - self.sar)
        self.sar = side * min(side * projected, side * adverse, side * previous)
        return False

    def _entry_direction(self, bar: MacroBar) -> int:
        ema, ema_ema = self.dema_values
        if not ema:
            self.dema_values = bar.close, bar.close
            return 0
        previous = 2 * ema - ema_ema
        ema += 2 * (bar.close - ema) / 21
        ema_ema += 2 * (ema - ema_ema) / 21
        self.dema_values = ema, ema_ema
        prior = self.dema_slope
        self.dema_slope = signed(2 * ema - ema_ema - previous)
        return (
            self.dema_slope
            if (
                len(self.bars) >= 40
                and self.dema_slope != prior
                and self.dema_slope == self._breakout(3)
            )
            else 0
        )

    def notify_order(self, order: bt.Order) -> None:
        prior_sign = self._last_pos_sign
        super().notify_order(order)
        side = self._last_pos_sign
        if side and side != prior_sign:
            # Anchor the trail to the actual next-open execution price.
            self.extreme = float(order.executed.price)
            self.sar = self.extreme - side * 2.5 * self.signal_atr
            self.acceleration = 0.01

    def _breakout(self, period: int) -> int:
        if len(self.bars) <= period:
            return 0
        prior = self.bars[-period - 1 : -1]
        close = self.bars[-1].close
        return int(close > max(b.high for b in prior)) - int(
            close < min(b.low for b in prior)
        )
