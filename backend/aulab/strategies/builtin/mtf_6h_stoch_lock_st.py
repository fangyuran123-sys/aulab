"""6H 嵌入式随机指标趋势锁(3-Bar Stoch-Lock) + SuperTrend(14, 3.0)（1h 零延迟托管）— W162 官方 DUAL_PASS。

核心逻辑：
1. 在 1h 引擎内按交易日时钟实时封柱 6H K 线（+0h 零延迟）；
2. 检测 6H 14 周期原始随机值 %K 首次连续 3 根锁定 >= 80（多）或 <= 20（空），叠加 6 根 6H CLV 同向确认；
3. 零 Chandelier，采用 6H SuperTrend(14, 3.0) 翻转止损，在历史与冻结 OTC 双样本上同步抬升 H1-P2-Clean。
"""


from datetime import date

from aulab.sdk import BaseGoldStrategy, ParamSpec
from aulab.strategies.builtin._mtf_sealer import BucketSealer, MacroBar, Wilder
from aulab.strategies.builtin.supertrend_iar_trend import _supertrend_step


class Mtf6hStochLockStStrategy(BaseGoldStrategy):
    strategy_id = "builtin_mtf_6h_stoch_lock_st"
    strategy_name = "6H 嵌入式Stoch趋势锁 SuperTrend (1h托管)"
    category = "趋势跟踪"
    description = (
        "W162 零延迟 +0h 跨周期主力：在 1h 引擎内封柱 6H K 线，捕捉 6H 随机指标 %K(14) "
        "首次连续 3 根钝化锁死（>=80/<=20）+ CLV(6) 确认，6H SuperTrend(14, 3.0) 翻转离场。"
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
        self.risk_pct = 0.0
        atr = self.atr.value
        if atr is not None and atr > 0:
            if len(self.history) == 30:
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

    def _clv6(self) -> float:
        return (
            sum(
                (2.0 * b.close - b.high - b.low) / (b.high - b.low)
                for b in self.bars[-6:]
                if b.high > b.low
            )
            / 6.0
        )

    def _entry_direction(self) -> int:
        if len(self.bars) < 17:
            return 0
        values: list[float] = []
        for i in range(4):
            window = self.bars[-17 + i : len(self.bars) - 3 + i]
            low = min(b.low for b in window)
            high = max(b.high for b in window)
            values.append(100.0 * (window[-1].close - low) / max(high - low, 1e-12))
        prior, *lock = values
        pressure = self._clv6()
        if prior < 80.0 <= min(lock) and pressure > 0:
            return 1
        if prior > 20.0 >= max(lock) and pressure < 0:
            return -1
        return 0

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
