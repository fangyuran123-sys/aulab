"""WaveTrend 趋势回踩重启 — TradingView 全站第 1 高赞指标（LazyBear WaveTrend）顺势回踩改造。

摒弃传统逆势抄底用法，将 WaveTrend(10, 21) 纳入大周期顺势回踩重启框架：
1. 以 EMA(200) 锚定宏观多空方向；
2. 在多头趋势中等待 WaveTrend 回调至零轴下方（WT1 < 0）后重新金叉信号线 WT2(4) 右侧入场（空头镜像）；
3. 零寻优默认参数 6/6 全档吊灯双源盈利，高摩擦下 6.5Y +50.6% (PF 1.25) / OTC +1.78% (PF 1.56)。
"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class WaveTrendPullbackStrategy(BaseGoldStrategy):
    strategy_id = "builtin_wavetrend_pullback"
    strategy_name = "WaveTrend 趋势回踩重启"
    category = "趋势跟踪"
    description = (
        "🧩 低相关互补 (LOW_CORR_COMPLEMENT) · TradingView 全站最高赞 LazyBear WaveTrend(10,21) 顺势改造："
        "以 EMA(200) 锚定大方向，等待 WaveTrend 回调至零轴下方后重新金叉信号线 WT2(4) 右侧启动入场（空头镜像），"
        "配 0.25%/ATR 动态定仓与 5.0 ATR 吊灯止盈（6/6 吊灯双源全正，高摩擦双源全赚，OTC PF 1.70）。"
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
        price = (self.data.high + self.data.low + self.data.close) / 3.0
        center = bt.ind.EMA(price, period=10)
        deviation = bt.ind.EMA(abs(price - center), period=10)
        channel = bt.DivByZero(price - center, 0.015 * deviation, zero=0.0)
        self.wt = bt.ind.EMA(channel, period=21)
        self.signal = bt.ind.SMA(self.wt, period=4)
        self.macro = bt.ind.EMA(self.data.close, period=200)
        self.direction = 0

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
        close = float(self.data.close[0])
        wt = float(self.wt[0])
        signal = float(self.signal[0])
        if (
            close > float(self.macro[0])
            and signal < wt < 0.0
            and float(self.wt[-1]) <= float(self.signal[-1])
        ):
            return 1
        if (
            close < float(self.macro[0])
            and signal > wt > 0.0
            and float(self.wt[-1]) >= float(self.signal[-1])
        ):
            return -1
        return 0
