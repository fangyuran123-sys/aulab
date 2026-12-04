"""游程检验趋势聚类突破 — Wald-Wolfowitz 非参数游程 Z ≤ -1.0 门控 20 根突破。

源自非参数统计学 Wald-Wolfowitz 游程检验（完全不依赖涨跌幅大小与均线）：
1. 统计最近 25 根非零涨跌符号序列的游程数 R，计算标准化统计量 Z_runs；
2. 当 Z_runs ≤ -1.0（涨跌符号显著连续成簇、拒绝高频正负交替震荡）且收盘价突破前 20 根极值时入场；
3. 零寻优默认参数 6.5Y 最大回撤仅 11.26%（6/7 年正），6/6 全档吊灯双源盈利，OTC +3.28% (PF 2.99)。
"""

from math import sqrt

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class RunsZ25Indicator(bt.Indicator):
    lines = ("z",)

    def __init__(self) -> None:
        self.change = self.data - self.data(-1)
        self.signs: list[int] = []

    def next(self) -> None:
        change = float(self.change[0])
        if change != 0.0:
            self.signs.append(1 if change > 0.0 else -1)
            self.signs = self.signs[-25:]
        n = len(self.signs)
        positive = self.signs.count(1)
        cross_count = 2 * positive * (n - positive)
        self.lines.z[0] = float("nan")
        if n < 25 or cross_count <= n:
            return
        runs = 1 + sum(
            left != right for left, right in zip(self.signs[:-1], self.signs[1:], strict=True)
        )
        expected = cross_count / n + 1.0
        variance = cross_count * (cross_count - n) / (n**2 * (n - 1))
        self.lines.z[0] = (runs - expected) / sqrt(variance)


class RunsTestDonchianStrategy(BaseGoldStrategy):
    strategy_id = "builtin_runs_test_donchian"
    strategy_name = "游程检验趋势聚类突破"
    category = "趋势跟踪"
    description = (
        "🧩 低相关互补 (LOW_CORR_COMPLEMENT) · 非参数统计学 Wald-Wolfowitz 游程检验策略："
        "统计最近 25 根非零涨跌符号的游程聚类度 Z_runs ≤ -1.0，自动滤除来回交替震荡，"
        "门控 20 根 Donchian 突破（最大回撤仅 11.3%，与 S 级相关 0.44–0.54，6/6 吊灯全正，OTC +3.28% PF 2.99）。"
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
        self.runs = RunsZ25Indicator(self.data.close)
        self.upper_prior = bt.ind.Highest(self.data.high, period=20)(-1)
        self.lower_prior = bt.ind.Lowest(self.data.low, period=20)(-1)

    def on_bar(self) -> None:
        atr = float(self.atr[0])
        if atr <= 0:
            return
        close = float(self.data.close[0])
        direction = 0
        if float(self.runs.z[0]) <= -1.0:
            if close > float(self.upper_prior[0]):
                direction = 1
            elif close < float(self.lower_prior[0]):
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
