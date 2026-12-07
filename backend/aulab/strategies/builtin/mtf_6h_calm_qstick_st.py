"""6H 冷静波动 × Qstick(14) + SuperTrend(14, 3.0)（1h 零延迟托管）— W155 官方 DUAL_PASS 跨周期主力。

在 1h K 线上按品种交易日时钟实时封柱 6H 宏观 K 线（100% +0h 同柱成交，无需外部重采样）：
1. 在封柱后的 6H 序列上计算 Wilder ATR(14) 与前 30 根中位数，仅在冷静波动期触发；
2. 6H 收盘突破前一根 6H 高/低点、顺应 20 根 6H 均线方向且 14 根 6H 实体均值 Qstick(14) 同向；
3. 零 Chandelier，采用 6H SuperTrend(14, 3.0) 翻转止损，次根 1h 开盘成交。
"""


from datetime import date
from statistics import median

from aulab.sdk import BaseGoldStrategy, ParamSpec
from aulab.strategies.builtin._mtf_sealer import BucketSealer, MacroBar, Wilder
from aulab.strategies.builtin.supertrend_iar_trend import _supertrend_step


class Mtf6hCalmQstickStStrategy(BaseGoldStrategy):
    strategy_id = "builtin_mtf_6h_calm_qstick_st"
    strategy_name = "6H 冷静波动×Qstick SuperTrend (1h托管)"
    category = "趋势跟踪"
    description = (
        "W155 零延迟 +0h 跨周期主力：在 1h 引擎内按交易日时钟封柱 6H K 线，"
        "冷静波动（ATR<=前30中位）叠加 6H 破位、SMA(20) 与 Qstick(14) 同向，6H SuperTrend(14, 3.0) 离场。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    param_specs = (
        ParamSpec(
            name="exit_width",
            label="6H SuperTrend ATR 倍数",
            type="float",
            default=3.0,
            min=1.5,
            max=4.5,
            step=0.5,
        ),
    )

    def on_init(self) -> None:
        self.sealer = BucketSealer(self._instrument, 6)
        self.width = float(self.param("exit_width"))
        self.bars: list[MacroBar] = []
        self.atr = Wilder(14)
        self.history: list[float] = []
        self.calm = False
        self.risk_pct = 0.0
        self.st_dir = 0
        self.st_flip = 0
        self.st_upper = 0.0
        self.st_lower = 0.0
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
            self._update_supertrend(bar, prior)
        self.bars = (self.bars + [bar])[-25:]
        self.calm = False
        self.risk_pct = 0.0
        atr = self.atr.value
        if atr is not None and atr > 0:
            if len(self.history) == 30:
                self.calm = atr <= median(self.history)
                rank = sum((x < atr) + 0.5 * (x == atr) for x in self.history) / 30.0
                self.risk_pct = 0.5 * (1.5 - rank)
            self.history = (self.history + [atr])[-30:]

    def _update_supertrend(self, bar: MacroBar, prior: MacroBar) -> None:
        self.st_flip = 0
        atr = self.atr.value
        if atr is None:
            return
        midpoint = (bar.high + bar.low) / 2.0
        upper, lower = midpoint + self.width * atr, midpoint - self.width * atr
        direction = self.st_dir
        if not direction:
            self.st_dir, self.st_upper, self.st_lower = -1, upper, lower
            return
        self.st_dir, self.st_upper, self.st_lower = _supertrend_step(
            direction, self.st_upper, self.st_lower, prior.close, bar.close, upper, lower
        )
        if self.st_dir != direction:
            self.st_flip = self.st_dir

    def _entry_direction(self) -> int:
        if len(self.bars) < 21 or not self.calm:
            return 0
        bar, prior = self.bars[-1], self.bars[-2]
        side = int(bar.close > prior.high) - int(bar.close < prior.low)
        if not side:
            return 0
        bias = bar.close - sum(b.close for b in self.bars[-20:]) / 20.0
        if side * bias <= 0:
            return 0
        body = sum(b.close - b.opening for b in self.bars[-14:])
        return side if side * body > 0 else 0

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
            side = 1 if position > 0 else -1
            if self.st_flip == -side:
                self.close_position("supertrend_flip")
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
