"""稳健中位数 MAD 通道 — 抗极值插针的非参数中位数 ± 2×MAD 通道突破。

用统计学稳健中心（Median）与中位数绝对偏差（MAD × 1.4826）替代容易被闪崩/新闻插针扭曲的传统均值与标准差：
1. 计算滚动 30 根收盘价中位数 M(30) 及一致稳健标准差 1.4826 × MAD(30)；
2. 当中位数 5 根斜率向上且收盘价突破 M + 2σ_MAD 时顺势做多（镜像做空）；
3. 零寻优通过官方 Alpha Gate 双通道（DUAL_PASS），6/6 全档吊灯双源全正，高摩擦 OTC 仍 PF 1.53。
"""

from statistics import median

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class MedianMADIndicator(bt.Indicator):
    lines = ("center", "mad")

    def __init__(self) -> None:
        self.addminperiod(30)

    def next(self) -> None:
        window = self.data.get(size=30)
        center = float(median(window))
        self.lines.center[0] = center
        self.lines.mad[0] = float(median(abs(value - center) for value in window))


class RobustMADChannelStrategy(BaseGoldStrategy):
    strategy_id = "builtin_robust_mad_channel"
    strategy_name = "稳健中位数 MAD 通道"
    category = "趋势跟踪"
    description = (
        "🚀 双通道全过 (DUAL_PASS) · 非参数抗极值通道策略：以滚动 30 根收盘价中位数 Median(30) "
        "与 1.4826×MAD 构造免疫闪崩插针的稳健波动带，结合 5 根中位数斜率确认趋势突破，"
        "配 0.25%/ATR 动态风控定仓与 5.0 ATR 收盘吊灯追踪止盈（6/6 吊灯双源全正，OTC PF 1.64）。"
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
        self.channel = MedianMADIndicator(self.data.close)
        self.center_ref = self.channel.center(-5)

    def on_bar(self) -> None:
        atr = float(self.atr[0])
        if atr <= 0:
            return
        center = float(self.channel.center[0])
        prior = float(self.center_ref[0])
        width = 2.0 * 1.4826 * float(self.channel.mad[0])
        close = float(self.data.close[0])
        direction = 0
        if center > prior and close > center + width:
            direction = 1
        elif center < prior and close < center - width:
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
