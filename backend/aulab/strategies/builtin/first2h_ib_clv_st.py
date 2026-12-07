"""首两小时开盘区间 × CLV 线性信念仓位 + 宽 SuperTrend(14, 4.5) — Wave-3 零吊灯 1h 冠军。

整合 W133（零 Chandelier 1h 之王）与 W168（平滑线性 CLV 信念分级仓位）：
1. 按品种交易日时钟记录前 2 根 1h K 线高低点形成 First-2h Initial Balance (IB)；
2. 随后收盘首次有效突破 IB 上/下轨且 6 根 K 线收盘位置均值 CLV(6) 同向确认；
3. 零出场干预，入场仓位在 IAR 逆波动分位基础上按 |CLV(6)| 做平滑线性 [0.5, 1.0] 分级，
   宽 SuperTrend(14, 4.5) 翻转离场（100% 纯 OHLC、零 EMA200、零 Chandelier）。
"""


from datetime import date
from math import isfinite
from zoneinfo import ZoneInfo

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec
from aulab.strategies.builtin.supertrend_iar_trend import _supertrend_step


class _WideSupertrend(bt.Indicator):
    lines = ("direction", "flip")
    params = (("multiplier", 4.5),)

    def __init__(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=14)

    def _basic_bands(self) -> tuple[float, float]:
        hl2 = (self.data.high[0] + self.data.low[0]) / 2.0
        width = self.p.multiplier * self.atr[0]
        return hl2 + width, hl2 - width

    def nextstart(self) -> None:
        self.upper, self.lower = self._basic_bands()
        self.lines.direction[0], self.lines.flip[0] = -1, 0

    def next(self) -> None:
        previous = int(self.lines.direction[-1])
        direction, self.upper, self.lower = _supertrend_step(
            previous,
            self.upper,
            self.lower,
            self.data.close[-1],
            self.data.close[0],
            *self._basic_bands(),
        )
        self.lines.direction[0] = direction
        self.lines.flip[0] = direction if direction != previous else 0


def _clv6(data: bt.DataSeries, ago: int = 0) -> float:
    return (
        sum(
            (2.0 * data.close[i] - data.high[i] - data.low[i]) / (data.high[i] - data.low[i])
            for i in range(ago - 5, ago + 1)
            if data.high[i] > data.low[i]
        )
        / 6.0
    )


class First2hIbClvStStrategy(BaseGoldStrategy):
    strategy_id = "builtin_first2h_ib_clv_st"
    strategy_name = "首2小时开盘区间×CLV线性信念 SuperTrend"
    category = "时段动量"
    description = (
        "Wave-3 零吊灯 1h 总冠军：交易日首 2 小时 IB 突破 + CLV(6) 同向确认，"
        "结合 IAR 逆波动分位与平滑线性 [0.5, 1.0] CLV 信念分级定仓，宽 SuperTrend(14, 4.5) 翻转止损。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    param_specs = (
        ParamSpec(
            name="st_mult",
            label="SuperTrend ATR 倍数",
            type="float",
            default=4.5,
            min=3.0,
            max=5.5,
            step=0.5,
        ),
        ParamSpec(
            name="conviction_floor",
            label="CLV 弱信念仓位下限 (1.0=关闭分级)",
            type="float",
            default=0.5,
            min=0.35,
            max=1.0,
            step=0.05,
        ),
    )

    def on_init(self) -> None:
        self.st = _WideSupertrend(self.data, multiplier=float(self.param("st_mult")))
        self.atr = self.st.atr
        self.atr_history: list[float] = []
        self.last_entry_day: date | None = None
        self.ib_day: date | None = None
        self.ib_count = 0
        self.ib_valid = False
        self.ib_high = 0.0
        self.ib_low = 0.0
        self.day: date | None = None

    def _update_structure(self, day: date) -> None:
        if day != self.ib_day:
            self.ib_valid = self.ib_day is not None
            if self._instrument == "AU":
                local = self.bar_datetime().astimezone(ZoneInfo("Asia/Shanghai"))
                self.ib_valid = self.ib_valid and local.hour == 21 and local.minute == 0
            self.ib_day = day
            self.ib_count = 0
        self.ib_count += 1
        if not self.ib_valid or self.ib_count > 2:
            return
        high, low = float(self.data.high[0]), float(self.data.low[0])
        if self.ib_count == 1:
            self.ib_high, self.ib_low = high, low
        else:
            self.ib_high = max(self.ib_high, high)
            self.ib_low = min(self.ib_low, low)

    def prenext(self) -> None:
        self.next()

    def next(self) -> None:
        self.day = assign_trading_day(self.bar_datetime(), self._instrument)
        self._update_structure(self.day)
        super().next()
        atr = self.atr[0]
        if len(self.data) > 14 and isfinite(atr) and atr > 0:
            self.atr_history = (self.atr_history + [float(atr)])[-100:]

    def _entry_direction(self) -> int:
        if not self.ib_valid or self.ib_count <= 2:
            return 0
        close, prior = float(self.data.close[0]), float(self.data.close[-1])
        if prior <= self.ib_high < close:
            side = 1
        elif prior >= self.ib_low > close:
            side = -1
        else:
            return 0
        return side if side * _clv6(self.data) > 0 else 0

    def _conviction_scale(self) -> float:
        floor = float(self.param("conviction_floor"))
        if floor >= 1.0:
            return 1.0
        return min(1.0, max(floor, abs(_clv6(self.data)) / 0.50))

    def on_bar(self) -> None:
        if self._active_order_ref is not None:
            return
        atr, position = self.atr[0], self.get_position()
        if position:
            side = 1 if position > 0 else -1
            if int(self.st.flip[0]) == -side:
                self.close_position("supertrend_flip")
            return
        if (
            self.day is None
            or self.day == self.last_entry_day
            or len(self.atr_history) < 100
            or not (isfinite(atr) and atr > 0)
        ):
            return
        side = self._entry_direction()
        if not side:
            return
        rank = (
            sum((prior < atr) + 0.5 * (prior == atr) for prior in self.atr_history) / 100.0
        )
        risk_pct = 0.25 * (1.5 - rank)
        raw_size = min(20, self.atr_unit_size(float(atr), risk_pct=risk_pct, min_lots=1))
        if raw_size < 1:
            return
        size = max(1, int(raw_size * self._conviction_scale()))
        order = self.open_long(size=size) if side > 0 else self.open_short(size=size)
        if order is not None:
            self.last_entry_day = self.day
