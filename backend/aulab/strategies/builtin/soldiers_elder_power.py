"""三兵 Elder 多空能量趋势 (Three Soldiers + Elder Power) — ATR 过滤三连实体 + 10 周期平滑 Elder 净能量 + 5L/3S 非对称吊灯。

结合经典价格行为语法与 Alexander Elder 多空能量（Bull/Bear Power）：
1. 连续 3 根同向递进实体且每根实体 ≥ 0.35 ATR，同时收盘突破前 20 根极值；
2. 叠加 10 周期平滑 Elder Range Power ((H+L-2×EMA13)/ATR > ±0.25) 确认净买压/净卖压优势；
3. 采用 IAR 逆波动分位定仓与 5.0L / 3.0S 非对称收盘吊灯（匹配黄金慢涨急跌微结构）。
"""

from math import isfinite

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class SoldiersElderPowerStrategy(BaseGoldStrategy):
    strategy_id = "builtin_soldiers_elder_power"
    strategy_name = "三兵 Elder 多空能量趋势"
    category = "趋势跟踪"
    description = (
        "价格行为与订单流能量共振策略：要求连续 3 根 ≥0.35 ATR 同向递进实体突破前 20 根极值，"
        "并由 10 周期平滑 Elder 净能量确认买/卖压，配 IAR 逆波动分位定仓与 5L/3S 非对称收盘吊灯。"
    )
    default_timeframe = "1h"
    supported_instruments = ("XAU", "GC", "AU")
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
        self.atr_history: list[float] = []
        self.direction = 0
        self.risk_pct = 0.0

        ema = bt.ind.EMA(self.data.close, period=13)
        power = bt.DivByZero(self.data.high + self.data.low - 2 * ema, self.atr, zero=0.0)
        self.net_power = bt.ind.SMA(power, period=10)

    def prenext(self) -> None:
        atr = float(self.atr[0])
        if isfinite(atr) and atr > 0:
            self.atr_history.append(atr)

    def entry_direction(self, atr: float) -> int:
        if len(self.data) <= 20:
            return 0
        o, high, low, c = self.data.open, self.data.high, self.data.low, self.data.close
        prior_high = max(high.get(ago=-1, size=20))
        prior_low = min(low.get(ago=-1, size=20))
        if (
            self.net_power[0] > 0.25
            and c[0] > prior_high
            and c[0] > c[-1] > c[-2]
            and all(c[i] > o[i] and c[i] - o[i] >= 0.35 * self.atr[i] for i in (-2, -1, 0))
        ):
            return 1
        if (
            self.net_power[0] < -0.25
            and c[0] < prior_low
            and c[0] < c[-1] < c[-2]
            and all(c[i] < o[i] and o[i] - c[i] >= 0.35 * self.atr[i] for i in (-2, -1, 0))
        ):
            return -1
        return 0

    def next(self) -> None:
        atr = float(self.atr[0])
        self.direction = self.entry_direction(atr)
        self.risk_pct = 0.0
        if isfinite(atr) and atr > 0:
            if self.direction and len(self.atr_history) == 100:
                rank = sum((past < atr) + 0.5 * (past == atr) for past in self.atr_history) / 100
                self.risk_pct = 0.25 * (1.5 - rank)
            self.atr_history.append(atr)
            if len(self.atr_history) > 100:
                del self.atr_history[0]
        super().next()

    def notify_order(self, order: bt.Order) -> None:
        previous_side = self._last_pos_sign
        super().notify_order(order)
        if self._last_pos_sign != previous_side:
            self._peak_favorable_price = None

    def on_bar(self) -> None:
        atr = float(self.atr[0])
        if not isfinite(atr) or atr <= 0:
            return
        lots = min(20, self.atr_unit_size(atr, self.risk_pct, min_lots=1)) if self.risk_pct else 0
        width = float(self.param("trail_atr"))
        if self.get_position() < 0:
            width *= 0.6
        self.trade_chandelier_signal(self.direction, lots, width * atr, 0)
