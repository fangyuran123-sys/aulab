"""周度 TWAP 价值回踩趋势 — 零魔法参数周度锚定均价迁移 + 影线回踩企稳策略。

灵感源自 TradingView 开源 Anchored VWAP (ShigemiQuant Zuv3oRLl)，针对黄金跨券商实盘口径（部分 OTC 源无真实成交量）
提纯为纯 OHLC 等时加权周度 TWAP：
1. 按标的 Trading Session 交易日归属划分 ISO 自然周，逐根累计本周典型价 (H+L+C)/3 均值（本周 TWAP），
   同时保留上一完整交易周的收盘均值（上周 TWAP 基准）；
2. 本周第 2 根 K 线起：当本周 TWAP > 上周 TWAP（周度价值重心上移），且当根 K 线下影线回踩触及上一根的本周 TWAP 后
   收阳站稳其上方（Low <= prev_twap < Close 且 Close > Open）时顺势做多（空头镜像）；
3. 全程零均线/RSI/通道魔法参数，配 0.25%/ATR 风险预算定仓与 5.0 ATR 收盘确认式吊灯追踪止盈。
"""

from datetime import UTC

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec


class WeeklyTWAPIndicator(bt.Indicator):
    """按标的 Trading Session 交易日所属 ISO 周累计本周与上周典型价 TWAP。"""

    lines = ("current", "prior_week", "count")
    params = (("instrument", "XAU"),)

    def __init__(self) -> None:
        self._week: tuple[int, int] | None = None
        self._price_sum = 0.0
        self._prior = 0.0
        self._count = 0

    def next(self) -> None:
        dt_utc = self.data.datetime.datetime(0).replace(tzinfo=UTC)
        day = assign_trading_day(dt_utc, self.p.instrument)
        week = day.isocalendar()[:2]
        if week != self._week:
            self._prior = self._price_sum / self._count if self._count else 0.0
            self._week = week
            self._price_sum = 0.0
            self._count = 0
        typical = (float(self.data.high[0]) + float(self.data.low[0]) + float(self.data.close[0])) / 3.0
        self._price_sum += typical
        self._count += 1
        self.lines.current[0] = self._price_sum / self._count
        self.lines.prior_week[0] = self._prior
        self.lines.count[0] = float(self._count)


class WeeklyTWAPRetestStrategy(BaseGoldStrategy):
    strategy_id = "builtin_weekly_twap_retest"
    strategy_name = "周度 TWAP 价值回踩趋势"
    category = "趋势跟踪"
    description = (
        "零指标魔法参数的周度价值重心迁移回踩策略：按 Trading Session 划分交易周，当本周典型价 TWAP 相对上周"
        "重心上移且影线回踩前一根周内 TWAP 后收阳站稳时右侧顺势做多（空头镜像），"
        "配 0.25%/ATR 动态风控定仓与 5.0 ATR 收盘吊灯追踪止盈。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="atr_period", label="风控ATR周期", type="int", default=14, min=5, max=60),
        ParamSpec(name="trail_atr", label="吊灯追踪倍数(ATR)", type="float", default=5.0, min=2.0, max=8.0, step=0.25),
        ParamSpec(name="reentry_bars", label="止损冷却重入根数", type="int", default=0, min=0, max=40, step=2),
        ParamSpec(name="risk_pct", label="每ATR权益风险%(0=固定手数)", type="float", default=0.25, min=0.0, max=2.0, step=0.05),
        ParamSpec(name="lots", label="固定手数(risk_pct=0生效)", type="int", default=1, min=1, max=50),
    )

    def on_init(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=int(self.param("atr_period")))
        self.twap = WeeklyTWAPIndicator(self.data, instrument=self._instrument)
        self.prev_twap = self.twap.lines.current(-1)

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return

        atr = float(self.atr[0])
        if atr <= 0:
            return

        o = float(self.data.open[0])
        h = float(self.data.high[0])
        lo = float(self.data.low[0])
        c = float(self.data.close[0])

        twap = float(self.twap.lines.current[0])
        prior_week = float(self.twap.lines.prior_week[0])
        level = float(self.prev_twap[0])

        direction = 0
        if float(self.twap.lines.count[0]) >= 2.0 and prior_week > 0.0:
            if twap > prior_week and lo <= level < c and c > o:
                direction = 1
            elif twap < prior_week and h >= level > c and c < o:
                direction = -1

        risk_pct = float(self.param("risk_pct"))
        lots = (
            (self.atr_unit_size(atr, risk_pct) if risk_pct > 0 else int(self.param("lots")))
            if direction
            else 0
        )
        self.trade_chandelier_signal(
            direction=direction,
            size=lots,
            stop_distance=atr * float(self.param("trail_atr")),
            reentry_bars=int(self.param("reentry_bars")),
        )
