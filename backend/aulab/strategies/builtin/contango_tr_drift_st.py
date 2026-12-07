"""ATR 波动率升水 × TR 实体漂移(10) + SuperTrend(10, 3.0) — W113 零吊灯高 OTC 冠军。

核心逻辑：
1. 与 W108 共享 ATR(5)/ATR(20) < 0.85 升水压缩过滤、前 Bar 破位与 10 周期 TR 实体效率 >= 0.35；
2. 出场彻底替换为零 Chandelier 的 SuperTrend(10, 3.0) 翻转止损，独立 OTC 实盘与跨交易所期货表现极佳。
"""


from datetime import date
from math import isfinite

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec
from aulab.strategies.builtin.supertrend_iar_trend import _supertrend_step


class ContangoTrDriftStStrategy(BaseGoldStrategy):
    strategy_id = "builtin_contango_tr_drift_st"
    strategy_name = "ATR波动率升水×TR漂移 SuperTrend"
    category = "波动率突破"
    description = (
        "W113 零吊灯波动率升水主力：ATR(5)/ATR(20) < 0.85 压缩门控 + 10 周期 TR 净实体效率 >= 0.35，"
        "以 SuperTrend(10, 3.0) 翻转替代吊灯止损，实盘 OTC 与 COMEX/SHFE 移植性优异。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    param_specs = (
        ParamSpec(
            name="st_mult",
            label="SuperTrend ATR 倍数",
            type="float",
            default=3.0,
            min=2.0,
            max=4.5,
            step=0.5,
        ),
    )

    def on_init(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=14)
        self.sma = bt.ind.SMA(self.data.close, period=48)
        self.st_atr = bt.ind.ATR(self.data, period=10)
        self.fast_atr = bt.ind.ATR(self.data, period=5)
        self.slow_atr = bt.ind.ATR(self.data, period=20)
        self.true_range = bt.ind.TrueRange(self.data)
        self.atr_history: list[float] = []
        self.last_entry_day: date | None = None
        self.day: date | None = None
        self.st_dir = 0
        self.st_flip = 0
        self.st_upper = 0.0
        self.st_lower = 0.0
        self.st_mult = float(self.param("st_mult"))

    def prenext(self) -> None:
        self.next()

    def next(self) -> None:
        self.day = assign_trading_day(self.bar_datetime(), self._instrument)
        self._update_supertrend()
        super().next()
        atr = self.atr[0]
        if isfinite(atr) and atr > 0:
            self.atr_history.append(float(atr))
            if len(self.atr_history) > 100:
                del self.atr_history[0]

    def _update_supertrend(self) -> None:
        self.st_flip = 0
        previous = self.st_dir
        atr = self.st_atr[0]
        if not isfinite(atr):
            return
        midpoint = (float(self.data.high[0]) + float(self.data.low[0])) / 2.0
        upper = midpoint + self.st_mult * float(atr)
        lower = midpoint - self.st_mult * float(atr)
        if self.st_dir == 0:
            self.st_dir = -1
            self.st_upper, self.st_lower = upper, lower
            return
        self.st_dir, self.st_upper, self.st_lower = _supertrend_step(
            self.st_dir,
            self.st_upper,
            self.st_lower,
            float(self.data.close[-1]),
            float(self.data.close[0]),
            upper,
            lower,
        )
        if self.st_dir != previous:
            self.st_flip = self.st_dir

    def _risk_budget(self, atr: float) -> float:
        if len(self.atr_history) < 100:
            return 0.0
        rank = (
            sum((prior < atr) + 0.5 * (prior == atr) for prior in self.atr_history) / 100.0
        )
        return 0.0025 * (1.5 - rank)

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
            if self.st_flip == -side:
                self.close_position("supertrend_flip")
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
