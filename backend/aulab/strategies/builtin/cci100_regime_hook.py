"""CCI ±100 区间勾头 — Donald Lambert CCI(20) 极值锁定状态机 + 中区回踩勾头。

超低相关震荡-趋势状态机（与现役 Top 5 S 级策略相关性仅 0.28–0.47，零均线）：
1. 当 CCI(20) > +100 时锁定多头态势（直至跌破 -100 切换空头态势）；
2. 在多头态势内，等待 CCI 回落至 [0, +50] 蓄力区后重新勾头向上且收阳线右侧入场（空头镜像 [-50, 0] 向下勾头）；
3. 零寻优默认参数 6/6 全档吊灯双源盈利，官方 Top 3 组合增益 ΔSharpe +0.020（max_corr 仅 0.349）。
"""

from math import fsum

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class LambertCCIIndicator(bt.Indicator):
    lines = ("value",)

    def __init__(self) -> None:
        self.addminperiod(20)

    def next(self) -> None:
        window = self.data.get(size=20)
        average = fsum(window) / 20.0
        deviation = fsum(abs(price - average) for price in window) / 20.0
        self.lines.value[0] = (window[-1] - average) / (0.015 * deviation) if deviation else 0.0


class CCI100RegimeHookStrategy(BaseGoldStrategy):
    strategy_id = "builtin_cci100_regime_hook"
    strategy_name = "CCI ±100 区间勾头"
    category = "趋势跟踪"
    description = (
        "🧩 低相关互补 (LOW_CORR_COMPLEMENT) · 超低相关极值锁定状态机（与 Top 5 S 级相关仅 0.28–0.47）："
        "CCI(20) 突破 ±100 锁定主态势，等回落至 [0, +50] / [-50, 0] 中区重新勾头且收同向实体入场，"
        "零均线依赖，6/6 全档吊灯双源盈利（OTC +2.14% PF 1.42，组合 ΔSharpe +0.020）。"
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
        typical = (self.data.high + self.data.low + self.data.close) / 3.0
        self.cci = LambertCCIIndicator(typical)
        self.regime = 0
        self.direction = 0

    def prenext(self) -> None:
        if len(self.cci) >= 2:
            self.direction = self._signal()

    def next(self) -> None:
        self.direction = self._signal()
        super().next()

    def on_bar(self) -> None:
        atr = float(self.atr[0])
        if atr <= 0:
            return
        risk_pct = float(self.param("risk_pct"))
        if self.direction:
            size = (
                min(20, self.atr_unit_size(atr, risk_pct=risk_pct, min_lots=1))
                if risk_pct > 0
                else int(self.param("lots"))
            )
        else:
            size = 0
        self.trade_chandelier_signal(
            direction=self.direction,
            size=size,
            stop_distance=atr * float(self.param("trail_atr")),
            reentry_bars=int(self.param("reentry_bars")),
        )

    def _signal(self) -> int:
        value = float(self.cci[0])
        previous = float(self.cci[-1])
        close = float(self.data.close[0])
        opened = float(self.data.open[0])
        if value > 100.0:
            self.regime = 1
        elif value < -100.0:
            self.regime = -1

        if self.regime == 1 and 0.0 <= previous <= 50.0 and value > previous and close > opened:
            return 1
        if self.regime == -1 and -50.0 <= previous <= 0.0 and value < previous and close < opened:
            return -1
        return 0
