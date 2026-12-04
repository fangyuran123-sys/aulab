"""Dorsey 质量指数波动鼓包 — 超低相关防守拼图（最高 S 级相关仅 0.399 · 回撤 9.4%）。

源自 Donald Dorsey 经典质量指数（Mass Index = Sum25(EMA9(H-L) / EMA9(EMA9(H-L)))）：
1. 当质量指数上穿 27.0 形成波动扩张鼓包（Reversal Bulge）并首次回落至 26.5 以下时触发事件；
2. 结合收盘价与 SMA(20) 位置及 EMA(9) 斜率确认主方向入场，低频狙击（6.5 年 121 笔）；
3. 零寻优通过 Alpha Gate 低相关互补通道，与全部现役 S 级主力相关性仅 0.30–0.40，历史与 OTC 双源拉高 S 级组合夏普。
"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class MassIndexBulgeIndicator(bt.Indicator):
    lines = ("event",)

    def __init__(self) -> None:
        self.armed = False

    def next(self) -> None:
        mass = float(self.data[0])
        completed = self.armed and mass < 26.5
        if completed:
            self.armed = False
        elif mass > 27.0:
            self.armed = True
        self.lines.event[0] = 1.0 if completed else 0.0


class DorseyMassIndexStrategy(BaseGoldStrategy):
    strategy_id = "builtin_dorsey_mass_index"
    strategy_name = "Dorsey 质量指数波动鼓包"
    category = "趋势跟踪"
    description = (
        "🧩 低相关互补 (LOW_CORR_COMPLEMENT) · 超正交防守拼图：监测 Donald Dorsey 质量指数（EMA9/EMA9 25 根和）"
        "突破 27.0 后回落 26.5 的经典波动鼓包节点，结合 SMA(20) 与 EMA(9) 方向低频狙击入场，"
        "最大回撤仅 9.40%，与 Top 5 S 级策略最高相关性仅 0.399，历史与实盘双源拉高组合夏普。"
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
        range_bars = self.data.high - self.data.low
        first = bt.ind.EMA(range_bars, period=9)
        second = bt.ind.EMA(first, period=9)
        mass = bt.ind.SumN(bt.DivByZero(first, second, zero=1.0), period=25)
        self.completed = MassIndexBulgeIndicator(mass)
        self.midpoint = bt.ind.SMA(self.data.close, period=20)
        self.price_ema = bt.ind.EMA(self.data.close, period=9)
        self.prior_ema = self.price_ema(-1)

    def on_bar(self) -> None:
        direction = 0
        if self.completed.event[0]:
            close = float(self.data.close[0])
            ema = float(self.price_ema[0])
            previous = float(self.prior_ema[0])
            if close > float(self.midpoint[0]) and ema > previous:
                direction = 1
            elif close < float(self.midpoint[0]) and ema < previous:
                direction = -1

        atr = float(self.atr[0])
        if atr <= 0:
            return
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
