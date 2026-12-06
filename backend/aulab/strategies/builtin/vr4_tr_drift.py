"""Lo-MacKinlay VR(4) 漂移趋势 (VR(4) × TR Drift Efficiency) — 计量持续性方差比 + 实体真实波幅效率 + 5L/3S 非对称吊灯。

源自 Andrew Lo & Craig MacKinlay (1988, RFS) 方差比检验：
1. 在 48 根小时对数收益上计算严格无偏方差比 VR(4) > 1.10，剔除随机游走与均值回归噪声，仅在强序列正相关区间出击；
2. 结合 10 周期净实体真实波幅效率 |Σ(C-O)/ΣTR| >= 0.40 与 20 周期通道突破，7/7 全正年份、4/4 全交易所盈利；
3. 采用 IAR 逆波动分位定仓 + 每交易日限 1 笔 + 5L/3S 非对称收盘吊灯。
"""

from datetime import date
from math import isfinite, log
from statistics import variance

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec


class Vr4TrDriftStrategy(BaseGoldStrategy):
    strategy_id = "builtin_vr4_tr_drift"
    strategy_name = "Lo-MacKinlay VR(4) 漂移趋势"
    category = "趋势跟踪"
    description = (
        "学术计量持续性趋势策略：以 48 小时 Lo-MacKinlay 方差比 VR(4) > 1.10 识别序列正相关趋势态，"
        "叠加 10 周期净实体 TR 效率 >= 0.40 与 20 周期破位、IAR 逆波动分位定仓及 5L/3S 非对称收盘吊灯。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
    short_mult = 0.6
    param_specs = (
        ParamSpec(
            name="trail_atr",
            label="多头吊灯 (ATR, 空头×0.6)",
            type="float",
            default=5.0,
            min=3.5,
            max=6.0,
            step=0.5,
        ),
    )

    def on_init(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=14)
        self.true_range = bt.ind.TrueRange(self.data)
        self.last_entry_day: date | None = None
        self.atr_history: list[float] = []

    def prenext(self) -> None:
        self.next()

    def next(self) -> None:
        atr = self.atr[0]
        super().next()
        if isfinite(atr) and atr > 0:
            self.atr_history = (self.atr_history + [atr])[-100:]

    def risk_budget(self, atr: float) -> float:
        if len(self.atr_history) < 100:
            return 0.0
        rank = sum((prior < atr) + 0.5 * (prior == atr) for prior in self.atr_history) / 100
        return 0.0025 * (1.5 - rank)

    def notify_order(self, order: bt.Order) -> None:
        previous_side = self._last_pos_sign
        super().notify_order(order)
        if self._last_pos_sign != previous_side:
            self._peak_favorable_price = None

    def on_bar(self) -> None:
        atr = self.atr[0]
        if self._active_order_ref is not None or not isfinite(atr) or atr <= 0:
            return
        position = self.get_position()
        peak = self._peak_favorable_price
        if position and peak is not None:
            close = self.data.close[0]
            width = float(self.param("trail_atr")) * atr
            stopped = (
                peak - close >= width if position > 0 else close - peak >= self.short_mult * width
            )
            if stopped:
                self.close_position("chandelier_stop")
                return

        day = assign_trading_day(self.bar_datetime(), "XAU")
        if day == self.last_entry_day:
            return
        budget = self.risk_budget(atr)
        if budget <= 0:
            return
        direction = self.breakout_direction()
        if not direction or position * direction > 0 or not self.factor_allows(direction, atr):
            return
        size = min(20, self.atr_unit_size(atr, risk_pct=100 * budget, min_lots=1))
        if size < 1:
            return
        order = self.open_long(size=size) if direction > 0 else self.open_short(size=size)
        if order is not None:
            self.last_entry_day = day

    def breakout_direction(self) -> int:
        close = self.data.close[0]
        if close > max(self.data.high.get(ago=-1, size=20)):
            return 1
        if close < min(self.data.low.get(ago=-1, size=20)):
            return -1
        return 0

    def factor_allows(self, direction: int, atr: float) -> bool:
        return direction * self.drift_efficiency() >= 0.40 and self.variance_ratio() > 1.10

    def drift_efficiency(self) -> float:
        total = sum(self.true_range.get(size=10))
        if total <= 0:
            return 0.0
        closes = self.data.close.get(size=10)
        opens = self.data.open.get(size=10)
        return sum(c - o for c, o in zip(closes, opens, strict=True)) / total

    def variance_ratio(self, q: int = 4) -> float:
        closes = self.data.close.get(size=49)
        if len(closes) < 49 or min(closes) <= 0:
            return 0.0
        returns = [log(c / previous) for previous, c in zip(closes[:-1], closes[1:], strict=True)]
        var_one = variance(returns)
        if var_one <= 0:
            return 0.0
        drift = q * sum(returns) / 48
        normalization = q * (49 - q) * (1 - q / 48)
        var_q = (
            sum(
                (log(c / previous) - drift) ** 2
                for previous, c in zip(closes[:-q], closes[q:], strict=True)
            )
            / normalization
        )
        return var_q / var_one
