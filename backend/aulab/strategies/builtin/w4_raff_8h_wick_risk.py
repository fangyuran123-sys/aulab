"""Enter on a close outside the prior projected Raff regression channel. Exit by fixed opposite signal wick and a 2:1 reward-to-risk projection."""



from aulab.sdk import BaseGoldStrategy
from aulab.strategies.builtin._mtf_sealer import BucketSealer, MacroBar, Wilder, signed


class RaffRiskProjection8hWickRiskStrategy(BaseGoldStrategy):
    strategy_id = "builtin_w4_s6_raff_risk_projection_8h_wick_risk"
    strategy_name = "Wave4 · 8H Raff 回归通道影线风控"
    category = "趋势跟踪"
    description = "🚀 Wave4 超低相关双通道冠军（全库最大 r=0.355 · 10bp 0.926 / 30bp 0.530）：+0h 8H 收盘突破前 20 柱外推 Raff 线性回归通道，以信号柱反向极值为 1R 止损、2R 盈亏比目标离场。"
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")

    def on_init(self) -> None:
        self.atr14 = Wilder(14)
        self.bars: list[MacroBar] = []
        self.seals: tuple[MacroBar, ...] = ()
        self.sealer = BucketSealer(self._instrument, 8)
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
        adverse = self.anchor.low if side > 0 else self.anchor.high
        risk = side * (self.anchor.close - adverse)
        move = side * (bar.close - self.anchor.close)
        return move <= -risk or move >= 2 * risk

    def _entry(self, bar: MacroBar) -> int:
        window = self.bars[-21:-1]
        origin, slope, _ = self._fit(window)
        width = max(max(b.high - (origin + slope * i), origin + slope * i - b.low)
                    for i, b in enumerate(window))
        center = origin + slope * 20
        return self._break(bar.close, center - width, center + width)


    @staticmethod
    def _break(close: float, low: float, high: float) -> int:
        return int(close > high) - int(close < low)

    @staticmethod
    def _fit(window: list[MacroBar]) -> tuple[float, float, float]:
        mean = sum(b.close for b in window) / 20
        slope = sum((i - 9.5) * (b.close - mean) for i, b in enumerate(window)) / 665
        origin = mean - slope * 9.5
        error = (sum((b.close - origin - i * slope) ** 2
                     for i, b in enumerate(window)) / 18) ** 0.5
        return origin, slope, error
