"""Close breaks Donchian(20) with a directional real body of at least one prior ATR(14). Exit by fixed signal midpoint failure or a close beyond its directional wick."""



from aulab.sdk import BaseGoldStrategy
from aulab.strategies.builtin._mtf_sealer import BucketSealer, MacroBar, Wilder, signed


class NormGapRejection12hThrustBreakStrategy(BaseGoldStrategy):
    strategy_id = "builtin_w4_s6_norm_gap_rejection_12h_thrust_break"
    strategy_name = "Wave4 · 12H Donchian 强实体推力突破"
    category = "趋势跟踪"
    description = "🚀 Wave4 极低相关双通道冠军（全库最大 r=0.304 · 4bp 0.939 · OTC PF 2.63）：+0h 12H 实体≥1×ATR 且突破 Donchian(20)，跌破信号柱中点止损或突破方向极值止盈。"
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")

    def on_init(self) -> None:
        self.atr14 = Wilder(14)
        self.bars: list[MacroBar] = []
        self.seals: tuple[MacroBar, ...] = ()
        self.sealer = BucketSealer(self._instrument, 12)
        self.anchor: MacroBar | None = None

    def next(self) -> None:
        data = self.data
        stamp = self.bar_datetime()
        self.seals = self.sealer.push(
            stamp, float(data.open[0]), float(data.high[0]), float(data.low[0]), float(data.close[0])
        )
        super().next()
        self._consume(trade=False)

    def on_bar(self) -> None:
        self._consume(trade=True)

    def _consume(self, trade: bool) -> None:
        for bar in self.seals:
            if self.bars:
                true_range = max(bar.high, self.bars[-1].close) - min(bar.low, self.bars[-1].close)
                self.atr14.update(true_range)
                self.prior_atr14 = self.atr14.value
            self.bars.append(bar)
            if len(self.bars) > 42:
                self.bars.pop(0)
            self._decide(bar, trade)
        self.seals = ()

    def _decide(self, bar: MacroBar, trade: bool) -> None:
        if len(self.bars) < 22 or self.atr14.value is None:
            return
        if not trade or self._active_order_ref is not None:
            return
        position = signed(self.get_position())
        if position:
            if self._exit(position, bar):
                self.close_position("channel_exit")
            return
        direction = self._entry(bar)
        if direction:
            self._enter(direction, bar)

    def _enter(self, direction: int, bar: MacroBar) -> None:
        atr = self.atr14.value
        if atr is None or atr <= 0:
            return
        size = min(20, self.atr_unit_size(atr, risk_pct=0.5, min_lots=1))
        if size:
            enter = self.open_long if direction > 0 else self.open_short
            if enter(size=size) is not None:
                self.anchor = bar

    def _exit(self, side: int, bar: MacroBar) -> bool:
        if self.anchor is None:
            return False
        middle = (self.anchor.high + self.anchor.low) / 2
        extreme = self.anchor.high if side > 0 else self.anchor.low
        return side * (bar.close - middle) < 0 or side * (bar.close - extreme) > 0

    def _entry(self, bar: MacroBar) -> int:
        lo, hi = self._extremes(20)
        thrust = bar.close - bar.opening
        return int(bar.close > hi and thrust > self.prior_atr14) - int(
            bar.close < lo and thrust < -self.prior_atr14
        )


    def _extremes(self, n: int) -> tuple[float, float]:
        window = self.bars[-n - 1:-1]
        return min(b.low for b in window), max(b.high for b in window)
