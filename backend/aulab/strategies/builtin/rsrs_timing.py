"""Volume-weighted, volatility-damped right-skew RSRS timing."""

import backtrader as bt
import numpy as np

from aulab.sdk import BaseGoldStrategy, ParamSpec


class RsrsRegression(bt.Indicator):
    lines = ("beta", "r_squared", "volatility")
    params = (("period", 18),)

    def __init__(self) -> None:
        self.addminperiod(self.p.period + 1)

    def next(self) -> None:
        n = self.p.period
        low = np.array(self.data.low.get(size=n))
        high = np.array(self.data.high.get(size=n))
        volume = np.array(self.data.volume.get(size=n))
        weights = np.where(np.isfinite(volume) & (volume > 0), volume, 0.0)
        if np.count_nonzero(weights) < 2 or np.ptp(low[weights > 0]) == 0:
            weights = np.ones(n)

        x = low - np.average(low, weights=weights)
        y = high - np.average(high, weights=weights)
        xx = np.dot(weights, x * x)
        yy = np.dot(weights, y * y)
        xy = np.dot(weights, x * y)
        self.lines.beta[0] = xy / xx if xx and np.ptp(low) else float("nan")
        self.lines.r_squared[0] = min(1.0, xy * xy / (xx * yy)) if xx and yy else 0.0
        closes = np.array(self.data.close.get(size=n + 1))
        self.lines.volatility[0] = (
            np.std(np.diff(closes) / closes[:-1]) if np.all(closes[:-1] != 0) else float("nan")
        )


class RsrsTimingStrategy(BaseGoldStrategy):
    strategy_id = "builtin_rsrs_timing"
    strategy_name = "RSRS 阻力支撑相对强度多空择时"
    category = "趋势跟踪"
    description = (
        "将最高价对最低价的成交量加权回归斜率标准化，再按斜率、拟合度与波动率分位调整。"
        "超过正阈值做多，低于负阈值做空，中间区间持仓。成交量不足以拟合时采用等权回归。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="period", label="高低价回归窗口", type="int", default=18, min=3, max=100),
        ParamSpec(name="history", label="标准化与波动率分位窗口", type="int", default=200, min=3, max=1500),
        ParamSpec(name="threshold", label="多空对称阈值", type="float", default=0.75, min=0.05, max=4, step=0.05),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50),
    )

    def on_init(self) -> None:
        self.regression = RsrsRegression(self.data, period=int(self.param("period")))

    def on_bar(self) -> None:
        n = int(self.param("history"))
        if len(self.data) < self.regression.p.period + n:
            return
        slopes = np.array(self.regression.beta.get(size=n))
        vols = np.array(self.regression.volatility.get(size=n))
        if not (np.isfinite(slopes).all() and np.isfinite(vols).all()):
            return
        sigma = slopes.std()
        if sigma <= 1e-12:
            return
        z = (slopes[-1] - slopes.mean()) / sigma
        # Average rank of the latest volatility, including ties in the rolling window.
        rank = (
            np.count_nonzero(vols < vols[-1]) + (np.count_nonzero(vols == vols[-1]) + 1) / 2
        ) / n
        score = z * slopes[-1] * self.regression.r_squared[0] ** (2 * rank)
        threshold = self.param("threshold")
        if score > threshold and self.get_position() <= 0:
            self.open_long(size=self.param("lots"))
        elif score < -threshold and self.get_position() >= 0:
            self.open_short(size=self.param("lots"))
