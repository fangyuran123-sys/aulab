"""CHOP 分形维数突破 — Choppiness Index (14) < 38.2 趋势态门控 + 20 根 Donchian 突破。

源自 TradingView 内置 Choppiness Index（分形维数趋势度指标）：
1. 通过 14 根真实波幅之和与 14 根极差之比的对数映射衡量市场是「单边趋势」还是「无序震荡」；
2. 仅当 CHOP(14) < 38.2（确认非震荡定向展开态）且收盘价突破前 20 根高低点时入场，大幅过滤横盘假突破；
3. 零寻优通过官方 Alpha Gate 双通道（DUAL_PASS），6.5Y 最大回撤压至 14.18%。
"""

from math import log10

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class CHOPDonchianStrategy(BaseGoldStrategy):
    strategy_id = "builtin_chop_donchian"
    strategy_name = "CHOP 分形维数突破"
    category = "趋势跟踪"
    description = (
        "🚀 双通道全过 (DUAL_PASS) · 以分形维数 Choppiness Index(14) < 38.2 严格过滤震荡市，"
        "仅在单边趋势定向展开态触发 20 根 Donchian 通道突破，零均线、零成交量依赖，"
        "配 0.25%/ATR 动态风控定仓与 5.0 ATR 收盘吊灯追踪止盈（6.5Y 最大回撤 14.2%）。"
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
        tr = bt.ind.TrueRange(self.data)
        self.path = bt.ind.SumN(tr, period=14)
        high = bt.ind.Highest(self.data.high, period=14)
        low = bt.ind.Lowest(self.data.low, period=14)
        self.span = high - low
        self.upper_prior = bt.ind.Highest(self.data.high, period=20)(-1)
        self.lower_prior = bt.ind.Lowest(self.data.low, period=20)(-1)

    def on_bar(self) -> None:
        atr = float(self.atr[0])
        if atr <= 0:
            return
        close = float(self.data.close[0])
        direction = 0
        span = float(self.span[0])
        path = float(self.path[0])
        if span > 0 and path > 0 and 100.0 * log10(path / span) / log10(14.0) < 38.2:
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
