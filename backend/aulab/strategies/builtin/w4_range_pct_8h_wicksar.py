"""Prior normalized high-low range in bottom quartile of its prior 20; break the compressed Bar by close. Exit wick_sar."""


import backtrader as bt

from aulab.sdk import BaseGoldStrategy
from aulab.strategies.builtin._mtf_sealer import BucketSealer, MacroBar, Wilder, signed


class OscillatorRegimeStrategy(BaseGoldStrategy):
    strategy_id = "builtin_w4_s10_range_pct_8h_wick_sar"
    strategy_name = "Wave4 · 8H 极窄波动四分位挤压突破"
    description = "🧩 Wave4 波动压缩冠军（30bp 仍稳健盈利 +15.0% · 低相关）：+0h 8H 相对振幅跌入近 20 柱最低四分位后，次柱收盘向上/下突破压缩柱极值，锚定 Wick-SAR 跟踪离场。"
    category = "趋势跟踪"
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")

    def on_init(self) -> None:
        self.sealer = BucketSealer(self._instrument, 8) if 8 > 1 else None
        self.bars: list[MacroBar] = []
        self.seals: tuple[MacroBar, ...] = ()
        self.atr = Wilder(14)
        self.signal_atr = self.sar = self.extreme = 0.0
        self.acceleration = 0.01

    def next(self) -> None:
        timestamp = self.bar_datetime()
        opening, high, low, close = (float(line[0]) for line in (
            self.data.open, self.data.high, self.data.low, self.data.close
        ))
        if self.sealer is None:
            self.seals = (MacroBar(timestamp, timestamp.date(), opening, high, low, close),)
        else:
            self.seals = self.sealer.push(timestamp, opening, high, low, close)
        super().next()
        self._consume(trade=False)

    def on_bar(self) -> None:
        self._consume(trade=True)

    def _consume(self, trade: bool) -> None:
        for bar in self.seals:
            previous = self.bars[-1] if self.bars else None
            previous_close = previous.close if previous else bar.close
            true_range = max(bar.high, previous_close) - min(bar.low, previous_close)
            self.atr.update(true_range)
            self.bars.append(bar)
            if len(self.bars) > 22:
                self.bars.pop(0)
            direction = self._entry(bar, previous_close, true_range)
            if not trade or self._active_order_ref is not None:
                continue
            side = signed(self.get_position())
            if side:
                if self._exit(side, bar):
                    self.close_position("wick_sar")
            elif direction and self.atr.value:
                lots = min(20, self.atr_unit_size(self.atr.value, risk_pct=0.5, min_lots=1))
                enter = self.open_long if direction > 0 else self.open_short
                if lots:
                    if enter(size=lots) is not None:
                        self.signal_atr = self.atr.value

    def _entry(self, bar: MacroBar, previous_close: float, true_range: float) -> int:
        if len(self.bars) < 22:
            return 0
        earlier = self.bars[-22:-2]
        cutoff = sorted((b.high - b.low) / b.close for b in earlier)[4]
        compressed = self.bars[-2]
        if (compressed.high - compressed.low) / compressed.close > cutoff:
            return 0
        return int(bar.close > compressed.high) - int(bar.close < compressed.low)

    def _exit(self, side: int, bar: MacroBar) -> bool:
        prior = self.bars[-2]
        if side > 0:
            extreme, adverse, old_adverse = bar.high, bar.low, prior.low
        else:
            extreme, adverse, old_adverse = bar.low, bar.high, prior.high
        if side * (adverse - self.sar) <= 0:
            return True
        if side * (extreme - self.extreme) > 0:
            self.extreme = extreme
            self.acceleration = min(0.10, self.acceleration + 0.01)
        projected = self.sar + self.acceleration * (self.extreme - self.sar)
        self.sar = side * max(side * self.sar, min(side * projected, side * adverse, side * old_adverse))
        return False

    def notify_order(self, order: bt.Order) -> None:
        prior_side = self._last_pos_sign
        super().notify_order(order)
        side = self._last_pos_sign
        if side and side != prior_side:
            self.extreme = float(order.executed.price)
            self.sar = self.extreme - side * 2.5 * self.signal_atr
            self.acceleration = 0.01
