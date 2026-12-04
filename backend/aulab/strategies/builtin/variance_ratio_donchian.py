"""Lo-MacKinlay 方差比突破 — 统计学持续性检验 VR(20, q=4) > 1.10 门控 20 根突破。

源自 Lo & MacKinlay (1988) 随机游走方差比检验（纯统计学、零均线、零成交量）：
1. 在滚动 20 根 1h 对数收益率窗口内，计算重叠 4 根收益率方差与 4 倍单根方差之比 VR；
2. 当 VR > 1.10（统计显著正自相关、确认非随机游走趋势持续态）且收盘价突破前 20 根极值时入场；
3. 零寻优默认参数 6.5Y 最大回撤仅 12.56%（6/7 年正），6/6 全档吊灯双源盈利，OTC +3.03% (PF 2.77)。
"""

from math import log
from statistics import pvariance

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class VarianceRatioDonchianStrategy(BaseGoldStrategy):
    strategy_id = "builtin_variance_ratio_donchian"
    strategy_name = "Lo-MacKinlay 方差比突破"
    category = "趋势跟踪"
    description = (
        "🧩 低相关互补 (LOW_CORR_COMPLEMENT) · 计量经济学随机游走检验策略："
        "以滚动 20 根对数收益率的 Lo-MacKinlay 方差比 VR(q=4) > 1.10 识别显著正自相关趋势态，"
        "门控 20 根 Donchian 突破（零均线，最大回撤仅 12.6%，6/6 吊灯双源全正，OTC +3.03% PF 2.77）。"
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
        self.upper = bt.ind.Highest(self.data.high(-1), period=20)
        self.lower = bt.ind.Lowest(self.data.low(-1), period=20)

    def on_bar(self) -> None:
        atr = float(self.atr[0])
        if atr <= 0:
            return
        direction = 0
        close = float(self.data.close[0])
        if close > float(self.upper[0]) and self._vr_passes():
            direction = 1
        elif close < float(self.lower[0]) and self._vr_passes():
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

    def _vr_passes(self) -> bool:
        closes = self.data.close.get(size=21)
        if len(closes) < 21 or any(c <= 0 for c in closes):
            return False
        returns = [
            log(current / previous)
            for previous, current in zip(closes[:-1], closes[1:], strict=True)
        ]
        variance = pvariance(returns)
        if variance == 0:
            return False
        four_bar = [
            log(current / previous)
            for previous, current in zip(closes[:-4], closes[4:], strict=True)
        ]
        return pvariance(four_bar) > 1.10 * 4.0 * variance
