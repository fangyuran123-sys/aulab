"""Dorsey 相对波动率突破 — 纯 OHLC 方向性波动率门控 + 20 根 Donchian 突破 + 宽幅吊灯。

源自 Donald Dorsey 相对波动率指数（Relative Volatility Index, 10 根标准差 + 14 根 Wilder 平滑）：
1. 用上涨/下跌 K 线的收盘价标准差衡量波动率扩张方向（RVI > 60 偏多，RVI < 40 偏空），完全不依赖成交量；
2. 当收盘价突破前 20 根高/低点且 RVI 方向一致时右侧入场，过滤假突破与死鱼震荡；
3. 零参数寻优默认参数即通过官方 Alpha Gate 双通道（DUAL_PASS · 6.5Y 夏普 1.008 / RM 8.24x）。
"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class DorseyRVIDonchianStrategy(BaseGoldStrategy):
    strategy_id = "builtin_dorsey_rvi_donchian"
    strategy_name = "Dorsey 相对波动率突破"
    category = "趋势跟踪"
    description = (
        "🚀 双通道全过 (DUAL_PASS) · Donald Dorsey 相对波动率指数（10 根标准差 + 14 根 Wilder 平滑）"
        "门控 20 根 Donchian 突破：RVI > 60 确认向上波动扩张做多、RVI < 40 确认向下波动扩张做空，"
        "零均线、零成交量依赖，配 0.25%/ATR 动态风控定仓与 5.0 ATR 收盘吊灯追踪止盈。"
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
        close = self.data.close
        before = close(-1)
        sd = bt.ind.StdDev(close, period=10)
        up = bt.ind.SMMA(bt.If(close > before, sd, 0.0), period=14)
        down = bt.ind.SMMA(bt.If(close < before, sd, 0.0), period=14)
        self.rvi = bt.DivByZero(100.0 * up, up + down, zero=50.0)
        self.upper = bt.ind.Highest(self.data.high(-1), period=20)
        self.lower = bt.ind.Lowest(self.data.low(-1), period=20)

    def on_bar(self) -> None:
        direction = 0
        close = float(self.data.close[0])
        if close > float(self.upper[0]) and float(self.rvi[0]) > 60.0:
            direction = 1
        elif close < float(self.lower[0]) and float(self.rvi[0]) < 40.0:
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
