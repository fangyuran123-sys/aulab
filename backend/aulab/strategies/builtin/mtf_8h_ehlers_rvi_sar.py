"""8H Ehlers RVI(6) 活力动能 + 慢速抛物线 Slow-SAR(2.5 ATR)（1h 零延迟托管）— W155 官方 DUAL_PASS 四市场全胜。

核心逻辑：
1. 在 1h 引擎内按交易日时钟封柱 8H 宏观 K 线（100% +0h 同柱成交，与原生 8H 相关性 r=1.0000）；
2. 8H 收盘破前 Bar 高/低点、顺应 20 根 8H 均线，且对称加权 Ehlers RVI(6) 位于零轴同侧并强于信号线；
3. 零 Chandelier，采用入场锚定 2.5 ATR 起点的慢速收盘抛物线 Slow-SAR（af 0.01->0.10），四市场 3x 成本全正。
"""


from datetime import date

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec
from aulab.strategies.builtin._mtf_sealer import BucketSealer, MacroBar, Wilder


class Mtf8hEhlersRviSarStrategy(BaseGoldStrategy):
    strategy_id = "builtin_mtf_8h_ehlers_rvi_sar"
    strategy_name = "8H Ehlers RVI 慢速抛物线SAR (1h托管)"
    category = "趋势跟踪"
    description = (
        "W155 零延迟 +0h 8H 跨周期主力：交易日时钟封柱 8H K 线，8H 破位 + SMA(20) + "
        "Ehlers 对称加权 RVI(6) 动能共振入场，慢速收盘抛物线 Slow-SAR(2.5 ATR, af 0.01/0.10) 追踪离场。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    param_specs = (
        ParamSpec(
            name="exit_width",
            label="初始 Slow-SAR 距离 (ATR)",
            type="float",
            default=2.5,
            min=1.5,
            max=4.0,
            step=0.5,
        ),
    )

    def on_init(self) -> None:
        self.sealer = BucketSealer(self._instrument, 8)
        self.width = float(self.param("exit_width"))
        self.bars: list[MacroBar] = []
        self.atr = Wilder(14)
        self.history: list[float] = []
        self.risk_pct = 0.0
        self.sar = 0.0
        self.extreme = 0.0
        self.af = 0.01
        self.signal_atr = 0.0
        self.seals: tuple[MacroBar, ...] = ()
        self.last_entry_day: date | None = None

    def next(self) -> None:
        data = self.data
        self.seals = self.sealer.push(
            self.bar_datetime(),
            float(data.open[0]),
            float(data.high[0]),
            float(data.low[0]),
            float(data.close[0]),
        )
        super().next()
        self._advance_seals(trade=False)

    def on_bar(self) -> None:
        self._advance_seals(trade=True)

    def _observe(self, bar: MacroBar) -> None:
        prior = self.bars[-1] if self.bars else None
        if prior is not None:
            tr = max(bar.high, prior.close) - min(bar.low, prior.close)
            self.atr.update(tr)
        self.bars = (self.bars + [bar])[-25:]
        self.risk_pct = 0.0
        atr = self.atr.value
        if atr is not None and atr > 0:
            if len(self.history) == 30:
                rank = sum((x < atr) + 0.5 * (x == atr) for x in self.history) / 30.0
                self.risk_pct = 0.5 * (1.5 - rank)
            self.history = (self.history + [atr])[-30:]

    def _vigor6(self, ago: int = 0) -> float:
        end = len(self.bars) + ago
        weights = (1, 3, 5, 6, 6, 6, 5, 3, 1)
        pairs = tuple(zip(self.bars[end - 9 : end], weights, strict=True))
        span = sum(w * (b.high - b.low) for b, w in pairs)
        return sum(w * (b.close - b.opening) for b, w in pairs) / span if span else 0.0

    def _entry_direction(self) -> int:
        if len(self.bars) < 21:
            return 0
        bar, prior = self.bars[-1], self.bars[-2]
        side = int(bar.close > prior.high) - int(bar.close < prior.low)
        if not side:
            return 0
        bias = bar.close - sum(b.close for b in self.bars[-20:]) / 20.0
        if side * bias <= 0:
            return 0
        rvi = self._vigor6(0)
        signal = (
            self._vigor6(-3) + 2.0 * self._vigor6(-2) + 2.0 * self._vigor6(-1) + rvi
        ) / 6.0
        return side if side * rvi > 0 and side * (rvi - signal) > 0 else 0

    def _check_slow_sar_exit(self, side: int) -> bool:
        bar, prior = self.bars[-1], self.bars[-2]
        favorable, adverse, prior_adverse = (
            (bar.high, bar.low, prior.low) if side > 0 else (bar.low, bar.high, prior.high)
        )
        if side * (bar.close - self.sar) <= 0:
            return True
        if side * (favorable - self.extreme) > 0:
            self.extreme = favorable
            self.af = min(0.10, self.af + 0.01)
        projected = self.sar + self.af * (self.extreme - self.sar)
        self.sar = side * min(side * projected, side * adverse, side * prior_adverse)
        return False

    def _advance_seals(self, trade: bool) -> None:
        for bar in self.seals:
            self._observe(bar)
            if trade:
                self._act_on_seal(bar)
        self.seals = ()

    def _act_on_seal(self, sealed: MacroBar) -> None:
        if self._active_order_ref is not None:
            return
        position = self.get_position()
        if position:
            if self._check_slow_sar_exit(1 if position > 0 else -1):
                self.close_position("anchored_slow_sar")
            return
        if not self.risk_pct or sealed.day == self.last_entry_day:
            return
        direction = self._entry_direction()
        if not direction:
            return
        atr = self.atr.value
        if atr is None or atr <= 0:
            return
        size = min(20, self.atr_unit_size(atr, risk_pct=self.risk_pct, min_lots=1))
        enter = self.open_long if direction > 0 else self.open_short
        if size and enter(size=size) is not None:
            self.last_entry_day = sealed.day
            self.signal_atr = atr

    def notify_order(self, order: bt.Order) -> None:
        before = self._last_pos_sign
        super().notify_order(order)
        side = self._last_pos_sign
        if side != before and side:
            price = float(order.executed.price)
            self.extreme = price
            self.sar = price - side * self.width * self.signal_atr
            self.af = 0.01
