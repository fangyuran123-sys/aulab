"""ATR 波动率升水 × TR 实体漂移效率(10) + 收盘吊灯 — W108 Wave-3 跨市场主力。

核心逻辑：
1. 波动率期限结构处于升水压缩态（ATR(5) / ATR(20) < 0.85），避开波动率尖峰期；
2. 当前收盘突破前一根高/低点、顺应 SMA(48) 中枢方向，且 10 根 K 线净实体占真实波幅和比例 >= 0.35；
3. IAR 逆波动分位定仓 + 每交易日限 1 笔 + 对称 5.0 ATR 收盘吊灯（四市场回测与 3 倍期货成本全正）。
"""


from datetime import date
from math import isfinite

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec


class ContangoTrDriftChandStrategy(BaseGoldStrategy):
    strategy_id = "builtin_contango_tr_drift_chand"
    strategy_name = "ATR波动率升水×TR漂移 吊灯趋势"
    category = "波动率突破"
    description = (
        "W108 波动率期限结构冠军：仅在 ATR(5)/ATR(20) < 0.85 升水压缩态触发，"
        "叠加前 Bar 破位、SMA(48) 方向与 10 周期 TR 净实体效率 >= 0.35，配合 IAR 定仓与 5.0 ATR 收盘吊灯。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    param_specs = (
        ParamSpec(
            name="trail_atr",
            label="对称收盘吊灯 (ATR)",
            type="float",
            default=5.0,
            min=3.5,
            max=6.0,
            step=0.5,
        ),
    )

    def on_init(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=14)
        self.sma = bt.ind.SMA(self.data.close, period=48)
        self.fast_atr = bt.ind.ATR(self.data, period=5)
        self.slow_atr = bt.ind.ATR(self.data, period=20)
        self.true_range = bt.ind.TrueRange(self.data)
        self.atr_history: list[float] = []
        self.last_entry_day: date | None = None
        self.day: date | None = None

    def prenext(self) -> None:
        self.next()

    def next(self) -> None:
        self.day = assign_trading_day(self.bar_datetime(), self._instrument)
        super().next()
        atr = self.atr[0]
        if isfinite(atr) and atr > 0:
            self.atr_history.append(float(atr))
            if len(self.atr_history) > 100:
                del self.atr_history[0]

    def _risk_budget(self, atr: float) -> float:
        if len(self.atr_history) < 100:
            return 0.0
        rank = (
            sum((prior < atr) + 0.5 * (prior == atr) for prior in self.atr_history) / 100.0
        )
        return 0.0025 * (1.5 - rank)

    def notify_order(self, order: bt.Order) -> None:
        previous_side = self._last_pos_sign
        super().notify_order(order)
        if self._last_pos_sign != previous_side:
            self._peak_favorable_price = None

    def _contango(self) -> bool:
        slow = self.slow_atr[0]
        return isfinite(slow) and slow > 0 and self.fast_atr[0] / slow < 0.85

    def _entry_direction(self) -> int:
        close = float(self.data.close[0])
        if close > float(self.data.high[-1]):
            side = 1
        elif close < float(self.data.low[-1]):
            side = -1
        else:
            return 0
        if side * (close - float(self.sma[0])) <= 0 or not self._contango():
            return 0
        total_range = sum(self.true_range.get(size=10))
        if total_range <= 0:
            return 0
        efficiency = (
            sum(float(self.data.close[i]) - float(self.data.open[i]) for i in range(-9, 1))
            / total_range
        )
        return side if side * efficiency >= 0.35 else 0

    def on_bar(self) -> None:
        if self._active_order_ref is not None:
            return
        atr = self.atr[0]
        position = self.get_position()
        if position:
            side = 1 if position > 0 else -1
            peak = self._peak_favorable_price
            if (
                peak is not None
                and isfinite(atr)
                and atr > 0
                and side * (peak - float(self.data.close[0]))
                >= float(self.param("trail_atr")) * float(atr)
            ):
                self.close_position("chandelier_stop")
            return
        if not isfinite(atr) or atr <= 0 or self.day is None or self.day == self.last_entry_day:
            return
        budget = self._risk_budget(float(atr))
        if not budget:
            return
        direction = self._entry_direction()
        if not direction:
            return
        size = min(20, self.atr_unit_size(float(atr), risk_pct=100.0 * budget, min_lots=1))
        if size < 1:
            return
        order = self.open_long(size=size) if direction > 0 else self.open_short(size=size)
        if order is not None:
            self.last_entry_day = self.day
