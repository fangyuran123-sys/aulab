"""日线 SMA(20) 穿越 × CLV(5) + 影线抛物线 Wick-SAR（1h 零延迟托管）— W102/W155 宏观稳压锚。

核心逻辑：
1. 在 1h 引擎内按交易日时钟封柱 1d 日线 K 线（98.44% +0h 同柱成交，r=0.99999）；
2. 日线收盘首次穿越 20 日均线且 5 日 CLV 均值 > 0.25 强势确认；
3. 零 Chandelier，采用经典日线影线触碰抛物线 Wick-SAR(2.5 ATR, af 0.02/0.20)，全历史 MDD 仅 3.39%、7/7 年全正，
   在 W144 组合留一法中独占 -1.30pp 回撤压降功劳。
"""


from datetime import date

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec
from aulab.strategies.builtin._mtf_sealer import BucketSealer, MacroBar, Wilder, signed


class Mtf1dWickSarStrategy(BaseGoldStrategy):
    strategy_id = "builtin_mtf_1d_wick_sar"
    strategy_name = "日线 SMA20×CLV 影线抛物线SAR (1h托管)"
    category = "趋势跟踪"
    description = (
        "W102/W155 宏观稳压主力：1h 引擎内封柱 1d 交易日 K 线，日线收盘穿越 SMA(20) 叠加 CLV(5)>0.25，"
        "影线抛物线 Wick-SAR(2.5 ATR, af 0.02/0.20) 止损（MDD 3.39%、7/7 年正收益、相关性仅 0.37）。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    param_specs = (
        ParamSpec(
            name="exit_width",
            label="初始 Wick-SAR 距离 (ATR)",
            type="float",
            default=2.5,
            min=1.5,
            max=4.0,
            step=0.5,
        ),
    )

    def on_init(self) -> None:
        self.sealer = BucketSealer(self._instrument, 24)
        self.width = float(self.param("exit_width"))
        self.bars: list[MacroBar] = []
        self.atr = Wilder(14)
        self.history: list[float] = []
        self.risk_pct = 0.0
        self.sar = 0.0
        self.extreme = 0.0
        self.af = 0.02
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
            if len(self.history) == 60:
                rank = sum((x < atr) + 0.5 * (x == atr) for x in self.history) / 60.0
                self.risk_pct = 0.5 * (1.5 - rank)
            self.history = (self.history + [atr])[-60:]

    def _bias20(self, ago: int = 0) -> float:
        end = len(self.bars) + ago
        return self.bars[end - 1].close - sum(b.close for b in self.bars[end - 20 : end]) / 20.0

    def _clv5(self) -> float:
        return (
            sum(
                (2.0 * b.close - b.high - b.low) / (b.high - b.low)
                for b in self.bars[-5:]
                if b.high > b.low
            )
            / 5.0
        )

    def _entry_direction(self) -> int:
        if len(self.bars) < 21:
            return 0
        side = signed(self._bias20(0))
        if not side:
            return 0
        return side if side * self._bias20(-1) <= 0 and side * self._clv5() > 0.25 else 0

    def _check_wick_sar_exit(self, side: int) -> bool:
        bar, prior = self.bars[-1], self.bars[-2]
        favorable, adverse, prior_adverse = (
            (bar.high, bar.low, prior.low) if side > 0 else (bar.low, bar.high, prior.high)
        )
        if side * (adverse - self.sar) <= 0:
            return True
        if side * (favorable - self.extreme) > 0:
            self.extreme = favorable
            self.af = min(0.20, self.af + 0.02)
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
            if self._check_wick_sar_exit(1 if position > 0 else -1):
                self.close_position("daily_parabolic_sar")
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
            self.af = 0.02
