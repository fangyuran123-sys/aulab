"""Madrid 均线丝带回踩 — 5 线完全扇形多空排列 + 回踩 EMA(30) 收回 EMA(20)。

源自 TradingView 经典高赞 Madrid Moving Average Ribbon（MMAR）：
1. 要求 EMA(10 / 20 / 30 / 50 / 100) 严格同向扇形排列且慢线 EMA(100) 斜率同向，彻底跳过均线纠缠震荡期；
2. 不追高，等待 K 线回踩触碰 EMA(30) 并以同向实体收盘站回 EMA(20) 之上/之下时右侧入场；
3. 零寻优默认参数 6.5Y 仅 301 笔低换手交易（夏普 0.815 / PF 1.43 / 6/7 年正），高摩擦双源均稳健盈利。
"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class MadridRibbonPullbackStrategy(BaseGoldStrategy):
    strategy_id = "builtin_madrid_ribbon_pullback"
    strategy_name = "Madrid 均线丝带回踩"
    category = "趋势跟踪"
    description = (
        "🧩 低相关互补 (LOW_CORR_COMPLEMENT) · TradingView 经典 Madrid 均线丝带策略："
        "要求 EMA(10/20/30/50/100) 完全同向扇形展开且慢线斜率一致，等待价格回踩触碰 EMA(30) "
        "并收同向实体站回 EMA(20) 后右侧入场，低换手（301 笔）、高摩擦双源全赚（OTC PF 1.58）。"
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
        self.ribbon = tuple(bt.ind.EMA(self.data.close, period=n) for n in (10, 20, 30, 50, 100))
        self.prior_slow = self.ribbon[-1](-1)

    def on_bar(self) -> None:
        direction = 0
        ema10, ema20, ema30, ema50, ema100 = (float(ema[0]) for ema in self.ribbon)
        prior_slow = float(self.prior_slow[0])
        close = float(self.data.close[0])
        op = float(self.data.open[0])
        if ema10 > ema20 > ema30 > ema50 > ema100 > prior_slow:
            if float(self.data.low[0]) <= ema30 and close > max(op, ema20):
                direction = 1
        elif ema10 < ema20 < ema30 < ema50 < ema100 < prior_slow:
            if float(self.data.high[0]) >= ema30 and close < min(op, ema20):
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
