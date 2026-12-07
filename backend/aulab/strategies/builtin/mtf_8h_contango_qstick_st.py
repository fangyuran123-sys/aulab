"""8H 波动率升水 × Qstick(6) + SuperTrend(10, 2.5)（1h 零延迟托管）— W144/W155 组合 LOO 头号功勋。

核心逻辑：
1. 在 1h 引擎内按交易日时钟封柱 8H K 线（99.14% +0h 同柱成交，r=0.99999）；
2. 8H 波动率期限结构升水压缩（ATR(5)/ATR(20) < 0.85）叠加 8H 破位、SMA(24) 与 6 根 8H 实体均值同向；
3. 零 Chandelier，采用 8H SuperTrend(10, 2.5) 翻转离场，是 H1-P2-Clean/Plus/Apex 组合最高边际 Sharpe 贡献腿。
"""


from datetime import date

from aulab.sdk import BaseGoldStrategy, ParamSpec
from aulab.strategies.builtin._mtf_sealer import BucketSealer, MacroBar, Wilder
from aulab.strategies.builtin.supertrend_iar_trend import _supertrend_step


class Mtf8hContangoQstickStStrategy(BaseGoldStrategy):
    strategy_id = "builtin_mtf_8h_contango_qstick_st"
    strategy_name = "8H 波动率升水×Qstick SuperTrend (1h托管)"
    category = "波动率突破"
    description = (
        "W144/W155 组合边际贡献头号主力：1h 引擎内封柱 8H K 线，8H ATR(5)/ATR(20) < 0.85 升水压缩 + "
        "8H 破位与 Qstick(6) 实体共振，8H SuperTrend(10, 2.5) 翻转止损（Duka 加压 Sharpe 1.280，MDD 10.9%）。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    param_specs = (
        ParamSpec(
            name="exit_width",
            label="8H SuperTrend ATR 倍数",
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
        self.fast_atr = Wilder(5)
        self.slow_atr = Wilder(20)
        self.st_atr = Wilder(10)
        self.history: list[float] = []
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
            self.fast_atr.update(tr)
            self.slow_atr.update(tr)
            self.st_atr.update(tr)
            self._update_supertrend(bar, prior)
        self.bars = (self.bars + [bar])[-25:]
        self.risk_pct = 0.0
        atr = self.atr.value
        if atr is not None and atr > 0:
            if len(self.history) == 30:
                rank = sum((x < atr) + 0.5 * (x == atr) for x in self.history) / 30.0
                self.risk_pct = 0.5 * (1.5 - rank)
            self.history = (self.history + [atr])[-30:]

    def _update_supertrend(self, bar: MacroBar, prior: MacroBar) -> None:
        self.st_flip = 0
        atr = self.st_atr.value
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
        if len(self.bars) < 24:
            return 0
        bar, prior = self.bars[-1], self.bars[-2]
        side = int(bar.close > prior.high) - int(bar.close < prior.low)
        if not side:
            return 0
        bias = bar.close - sum(b.close for b in self.bars[-24:]) / 24.0
        if side * bias <= 0:
            return 0
        if (
            self.slow_atr.value is None
            or self.slow_atr.value <= 0
            or self.fast_atr.value is None
            or self.fast_atr.value / self.slow_atr.value >= 0.85
        ):
            return 0
        return side if side * sum(b.close - b.opening for b in self.bars[-6:]) > 0 else 0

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
