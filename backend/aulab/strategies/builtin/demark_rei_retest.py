"""DeMark REI 范围扩张重启 — Tom DeMark 8 根纯价格范围扩张指数回调重启。

源自 Tom DeMark 经典 Range Expansion Index（REI 8，完全不依赖均线与成交量）：
1. 通过对比高低点 2 根动量及前 5–8 根区间重叠条件计算纯 OHLC 范围扩张强度 REI ∈ [-100, +100]；
2. 结合 100 根价格自洽方向，等待 REI 跌破 -45 超卖区后重新上穿 -45 且收阳时顺势做多（空头镜像 +45 下穿）；
3. 零寻优默认参数 6.5Y 夏普 0.794（6/7 年正、6 档高原极平 0.77–0.86），高摩擦 OTC 仍 +1.81% (PF 1.58)。
"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class RangeExpansionIndexIndicator(bt.Indicator):
    lines = ("value",)

    def __init__(self) -> None:
        high, low, close = self.data.high, self.data.low, self.data.close
        high_momentum = high - high(-2)
        low_momentum = low - low(-2)
        overlaps_range = bt.And(
            high >= bt.Min(low(-5), low(-6)),
            low <= bt.Max(high(-5), high(-6)),
        )
        overlaps_close = bt.And(
            high(-2) >= bt.Min(close(-7), close(-8)),
            low(-2) <= bt.Max(close(-7), close(-8)),
        )
        qualified = bt.If(
            bt.Or(overlaps_range, overlaps_close),
            high_momentum + low_momentum,
            0.0,
        )
        numerator = bt.ind.SumN(qualified, period=8)
        denominator = bt.ind.SumN(abs(high_momentum) + abs(low_momentum), period=8)
        self.lines.value = 100.0 * bt.DivByZero(numerator, denominator)


class DeMarkREIRetestStrategy(BaseGoldStrategy):
    strategy_id = "builtin_demark_rei_retest"
    strategy_name = "DeMark REI 范围扩张重启"
    category = "趋势跟踪"
    description = (
        "🧩 低相关互补 (LOW_CORR_COMPLEMENT) · Tom DeMark 8 根范围扩张指数（纯 OHLC、零均线）："
        "顺应 100 根价格方向，等待 REI 探底回升上穿 -45 并收阳线重启做多（空头镜像下穿 +45 收阴），"
        "6 档吊灯高原极平（Sh 0.77–0.86），高摩擦 OTC 仍 +1.81% (PF 1.58)。"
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
        self.rei = RangeExpansionIndexIndicator(self.data)
        self.prior = self.rei.value(-1)
        self.trend_reference = self.data.close(-100)

    def on_bar(self) -> None:
        direction = 0
        close = float(self.data.close[0])
        op = float(self.data.open[0])
        rei = float(self.rei.value[0])
        prior = float(self.prior[0])
        ref = float(self.trend_reference[0])
        if close > max(op, ref) and rei > -45.0 >= prior:
            direction = 1
        elif close < min(op, ref) and rei < 45.0 <= prior:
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
