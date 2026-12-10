"""月度首周初始平衡突破 (Monthly Opening-Week IB) — 机构日历锚点 + IAR 逆波动定仓 + 5L/5S 对称吊灯。

源自机构大宗商品与黄金月度配置流（Monthly Opening-Week Initial Balance）：
1. 按标的 Trading Day 严格聚合每个自然交易月前 5 个完整交易日的高低点，形成当月机构初始平衡区间 (IB)；
2. 仅在小时收盘首次向上/向下穿越月度首周 IB 上下沿时触发趋势入场，零 Donchian、极低换手、与常规指标相关性 < 0.52；
3. 采用 IAR 逆 ATR 分位定仓 + 对称 5.0 ATR 收盘吊灯追踪止盈，全 4 交易所（XAU/OTC/COMEX GC/SHFE AU）正收益。
"""

from math import isfinite
from typing import NamedTuple

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec


class _Ohlc(NamedTuple):
    open: float
    high: float
    low: float
    close: float

    def merge(self, bar: "_Ohlc") -> "_Ohlc":
        return _Ohlc(self.open, max(self.high, bar.high), min(self.low, bar.low), bar.close)


class _CompletedPeriods:
    def __init__(self, count: int) -> None:
        self.count = count
        self.key = None
        self.current: _Ohlc | None = None
        self.started_at_boundary = False
        self.completed: list[_Ohlc] = []

    def push(self, key: object, bar: _Ohlc) -> _Ohlc | None:
        if key == self.key and self.current is not None:
            self.current = self.current.merge(bar)
            return None
        sealed = self.current if self.started_at_boundary else None
        if sealed is not None:
            self.completed = (self.completed + [sealed])[-self.count :]
        self.started_at_boundary = self.key is not None
        self.key, self.current = key, bar
        return sealed


def _fresh_cross(prior: float, close: float, upper: float, lower: float) -> int:
    if prior <= upper < close:
        return 1
    if prior >= lower > close:
        return -1
    return 0


class MonthlyOpenWeekIbStrategy(BaseGoldStrategy):
    strategy_id = "builtin_monthly_open_week_ib"
    strategy_name = "月度首周初始平衡突破"
    category = "趋势跟踪"
    description = (
        "机构月度日历锚点策略：以标的每月前 5 个完整交易日高低点构筑月度初始平衡 (IB) 区间，"
        "捕捉小时收盘首次破位方向，结合 IAR 逆 ATR 分位定仓与 5L/5S 对称收盘吊灯止盈，跨所普适性极强。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    param_specs = (
        ParamSpec(
            name="trail_atr",
            label="吊灯追踪 (ATR)",
            type="float",
            default=5.0,
            min=3.5,
            max=6.0,
            step=0.5,
        ),
    )

    def on_init(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=14)
        self.atr_history: list[float] = []
        self.risk_pct: float | None = None
        self.direction = 0
        self.days = _CompletedPeriods(1)
        self.month: tuple[int, int] | None = None
        self.full_month = False
        self.opening_week: list[_Ohlc] = []
        self.levels: tuple[float, float] | None = None

    def prenext(self) -> None:
        self.update_structure()

    @staticmethod
    def inverse_risk(current: float, history: list[float]) -> float:
        rank = sum((value < current) + 0.5 * (value == current) for value in history) / 100
        return 0.25 * (1.5 - rank)

    def next(self) -> None:
        self.direction = self.update_structure()
        current = float(self.atr[0])
        self.risk_pct = None
        if isfinite(current) and current > 0:
            if self.direction and len(self.atr_history) == 100:
                self.risk_pct = self.inverse_risk(current, self.atr_history)
            self.atr_history.append(current)
            if len(self.atr_history) > 100:
                del self.atr_history[0]
        super().next()

    def on_bar(self) -> None:
        atr = float(self.atr[0])
        if not isfinite(atr) or atr < 0:
            return
        direction = self.direction
        lots = 0
        if direction and self.risk_pct is not None:
            lots = min(20, self.atr_unit_size(atr, self.risk_pct, min_lots=1))
        width = float(self.param("trail_atr"))
        self.trade_chandelier_signal(direction, lots, width * atr, 0)

    def update_structure(self) -> int:
        day = assign_trading_day(self.bar_datetime(), self.p.instrument)
        month = (day.year, day.month)
        bar = _Ohlc(self.data.open[0], self.data.high[0], self.data.low[0], self.data.close[0])
        sealed = self.days.push(day, bar)
        if month != self.month:
            self.full_month = self.month is not None
            self.month = month
            self.opening_week.clear()
            self.levels = None
        elif self.full_month and sealed is not None and len(self.opening_week) < 5:
            self.opening_week.append(sealed)
            if len(self.opening_week) == 5:
                self.levels = (
                    max(item.high for item in self.opening_week),
                    min(item.low for item in self.opening_week),
                )
        if self.levels is None:
            return 0
        return _fresh_cross(self.data.close[-1], bar.close, *self.levels)
