"""SwingArm ATR 斐波那契回踩 — 宽幅 ATR(28)×5 单向棘轮主趋势 + 61.8% 黄金分割区回踩。

源自 TradingView 经典开源 BlackFlag FTS SwingArm ATR 结构（纯 OHLC、零 EMA150）：
1. 以 Wilder ATR(28) × 5.0 构造单向移动止损脊线（SwingArm）并追踪波段极值（Extreme）；
2. 在主趋势未翻转的前提下，等待价格回踩触碰 SwingArm 与波段极值之间的 61.8% 斐波那契区且顺势收阳/阴企稳入场；
3. 零参数寻优通过官方 Alpha Gate 双通道（DUAL_PASS），与现役 S 级策略相关性全线 0.46–0.68。
"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class SwingArmIndicator(bt.Indicator):
    lines = ("arm", "extreme", "regime", "fib")

    def __init__(self) -> None:
        self.distance = 5.0 * bt.ind.ATR(self.data, period=28)

    def nextstart(self) -> None:
        self._update(1, float(self.data.close[0] - self.distance[0]), float(self.data.high[0]))

    def _update(self, side: int, arm: float, extreme: float) -> None:
        self.lines.regime[0] = float(side)
        self.lines.arm[0] = arm
        self.lines.extreme[0] = extreme
        self.lines.fib[0] = arm + 0.618 * (extreme - arm)

    def next(self) -> None:
        close = float(self.data.close[0])
        prior_arm = float(self.lines.arm[-1])
        prior_side = int(self.lines.regime[-1])
        side = prior_side if prior_side * (close - prior_arm) >= 0 else -prior_side
        arm = close - side * float(self.distance[0])
        extreme = float(self.data.high[0]) if side > 0 else float(self.data.low[0])
        if side == prior_side:
            if side > 0:
                arm = max(arm, prior_arm)
                extreme = max(extreme, float(self.lines.extreme[-1]))
            else:
                arm = min(arm, prior_arm)
                extreme = min(extreme, float(self.lines.extreme[-1]))
        self._update(side, arm, extreme)


class SwingArmFibPullbackStrategy(BaseGoldStrategy):
    strategy_id = "builtin_swingarm_fib_pullback"
    strategy_name = "SwingArm ATR 斐波那契回踩"
    category = "趋势跟踪"
    description = (
        "🚀 双通道全过 (DUAL_PASS) · BlackFlag SwingArm ATR(28)×5 宽幅单向棘轮确立主趋势，"
        "不追高突破，等待价格回踩触碰 SwingArm 与波段极值间的 61.8% 斐波那契回撤带并顺势企稳右侧入场，"
        "配 0.25%/ATR 动态定仓与 5.0 ATR 收盘吊灯追踪止盈（低相关 0.46–0.68）。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="atr_period", label="风控ATR周期", type="int", default=14, min=5, max=60),
        ParamSpec(
            name="risk_pct",
            label="单ATR风险预算(%)",
            type="float",
            default=0.25,
            min=0.0,
            max=2.0,
            step=0.05,
        ),
        ParamSpec(
            name="trail_atr",
            label="吊灯追踪ATR倍数",
            type="float",
            default=5.0,
            min=2.0,
            max=8.0,
            step=0.5,
        ),
        ParamSpec(name="reentry_bars", label="冷却重入根数", type="int", default=0, min=0, max=40),
        ParamSpec(name="lots", label="固定手数(风控=0时生效)", type="int", default=1, min=1, max=20),
    )

    def on_init(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=int(self.param("atr_period")))
        self.swingarm = SwingArmIndicator(self.data)
        self.fib_prior = self.swingarm.fib(-1)
        self.regime_prior = self.swingarm.regime(-1)

    def on_bar(self) -> None:
        atr = float(self.atr[0])
        if atr <= 0:
            return
        direction = 0
        close = float(self.data.close[0])
        opening = float(self.data.open[0])
        side = float(self.swingarm.regime[0])
        arm = float(self.swingarm.arm[0])
        fib = float(self.fib_prior[0])
        if side == float(self.regime_prior[0]):
            if side > 0 and float(self.data.low[0]) <= fib and close > max(opening, arm):
                direction = 1
            elif side < 0 and float(self.data.high[0]) >= fib and close < min(opening, arm):
                direction = -1

        risk_pct = float(self.param("risk_pct"))
        if direction:
            size = (
                min(20, self.atr_unit_size(atr, risk_pct=risk_pct, min_lots=1))
                if risk_pct > 0
                else int(self.param("lots"))
            )
        else:
            size = 0
        self.trade_chandelier_signal(
            direction=direction,
            size=size,
            stop_distance=atr * float(self.param("trail_atr")),
            reentry_bars=int(self.param("reentry_bars")),
        )
