"""Adaptive 1D Local Linear Trend Kalman Filter + R/S Hurst Regime Switching."""

import math

import backtrader as bt
import numpy as np

from aulab.sdk import BaseGoldStrategy, ParamSpec


class KalmanTrendHurstIndicator(bt.Indicator):
    """2-state (level, velocity) Kalman filter with rolling R/S Hurst exponent."""

    lines = ("level", "velocity", "z_score", "hurst")
    params = (
        ("hurst_period", 72),
        ("atr_period", 14),
        ("process_noise", 0.02),
    )

    def __init__(self) -> None:
        h_period = max(24, int(self.p.hurst_period))
        atr_period = max(2, int(self.p.atr_period))
        self.addminperiod(max(h_period + 1, atr_period + 2))
        self.atr = bt.ind.ATR(self.data, period=atr_period)
        self._x: float | None = None
        self._v: float = 0.0
        self._p00: float = 1.0
        self._p01: float = 0.0
        self._p11: float = 1.0

    @staticmethod
    def _rs_hurst(returns: np.ndarray) -> float:
        n = len(returns)
        if n < 24 or np.ptp(returns) <= 1e-12:
            return 0.5
        lags = [max(8, n // 4), max(12, n // 2), n]
        xs: list[float] = []
        ys: list[float] = []
        for lag in lags:
            blocks = n // lag
            if blocks < 1:
                continue
            rs_vals: list[float] = []
            for b in range(blocks):
                seg = returns[b * lag : (b + 1) * lag]
                s = float(seg.std(ddof=0))
                if s <= 1e-12:
                    continue
                cum_dev = np.cumsum(seg - seg.mean())
                r = float(cum_dev.max() - cum_dev.min())
                if r > 0:
                    rs_vals.append(r / s)
            if rs_vals:
                xs.append(math.log(lag))
                ys.append(math.log(float(np.mean(rs_vals))))
        if len(xs) < 2:
            return 0.5
        x_arr = np.array(xs)
        y_arr = np.array(ys)
        denom = float(np.dot(x_arr - x_arr.mean(), x_arr - x_arr.mean()))
        if denom <= 1e-12:
            return 0.5
        slope = float(np.dot(x_arr - x_arr.mean(), y_arr - y_arr.mean())) / denom
        return max(0.05, min(0.95, slope))

    def next(self) -> None:
        close = float(self.data.close[0])
        atr_val = max(1e-6, float(self.atr[0]))
        if self._x is None:
            self._x = close
            self._v = 0.0
            self._p00 = atr_val * atr_val
            self._p01 = 0.0
            self._p11 = (atr_val * 0.25) ** 2

        # Predict step: x_k = x_{k-1} + v_{k-1}, v_k = 0.98 * v_{k-1} (lightly damped drift)
        x_pred = self._x + self._v
        v_pred = 0.98 * self._v
        q_pos = (atr_val * float(self.p.process_noise)) ** 2
        q_vel = q_pos * 0.25
        p00 = self._p00 + 2.0 * 0.98 * self._p01 + (0.98**2) * self._p11 + q_pos
        p01 = 0.98 * (self._p01 + 0.98 * self._p11)
        p11 = (0.98**2) * self._p11 + q_vel

        # Update step with observation noise scaled to current ATR^2
        r_obs = atr_val * atr_val
        innov = close - x_pred
        s_var = max(1e-12, p00 + r_obs)
        k0 = p00 / s_var
        k1 = p01 / s_var

        self._x = x_pred + k0 * innov
        self._v = v_pred + k1 * innov
        self._p00 = (1.0 - k0) * p00
        self._p01 = (1.0 - k0) * p01
        self._p11 = max(1e-12, p11 - k1 * p01)

        closes = np.array(self.data.close.get(size=int(self.p.hurst_period) + 1), dtype=float)
        rets = (
            np.diff(closes) / closes[:-1]
            if len(closes) >= 25 and np.all(closes[:-1] > 0)
            else np.zeros(0)
        )
        self.lines.level[0] = self._x
        self.lines.velocity[0] = self._v
        self.lines.z_score[0] = innov / math.sqrt(s_var)
        self.lines.hurst[0] = self._rs_hurst(rets)


class KalmanHurstRegimeStrategy(BaseGoldStrategy):
    strategy_id = "builtin_kalman_hurst_regime"
    strategy_name = "Kalman 卡尔曼状态滤波 + Hurst 市场切换"
    category = "趋势跟踪"
    description = (
        "二维卡尔曼滤波实时分离趋势水平与速度，再用滚动 R/S Hurst 指数识别行情状态："
        "趋势状态 (H >= 趋势阈值) 顺势跟踪，震荡状态 (H <= 回归阈值) 静默休息或高抛低吸均值回归。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="hurst_period", label="Hurst 状态窗口", type="int", default=72, min=32, max=200, step=8),
        ParamSpec(name="process_noise", label="卡尔曼响应灵敏度", type="float", default=0.06, min=0.01, max=0.5, step=0.01),
        ParamSpec(name="hurst_trend", label="趋势态 Hurst 阈值", type="float", default=0.50, min=0.45, max=0.70, step=0.02),
        ParamSpec(name="hurst_mr", label="震荡态 Hurst 阈值", type="float", default=0.44, min=0.30, max=0.52, step=0.02),
        ParamSpec(name="z_trend", label="趋势触发 Z-score", type="float", default=0.6, min=0.1, max=2.5, step=0.1),
        ParamSpec(name="z_mr", label="震荡回归 Z-score(0=震荡休眠)", type="float", default=0.0, min=0.0, max=3.0, step=0.2),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=2, max=100),
        ParamSpec(name="stop_mult", label="吊灯止损 ATR 倍数", type="float", default=4.5, min=0.5, max=10.0, step=0.5),
        ParamSpec(name="reentry_bars", label="同向重入冷却根数", type="int", default=10, min=0, max=200),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50),
        ParamSpec(name="risk_pct", label="每 ATR 权益占比%(0=固定手数)", type="float", default=0.0, min=0.0, max=5.0, step=0.05),
    )

    def on_init(self) -> None:
        self.kf = KalmanTrendHurstIndicator(
            self.data,
            hurst_period=int(self.param("hurst_period")),
            atr_period=int(self.param("atr_period")),
            process_noise=float(self.param("process_noise")),
        )

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        atr_val = float(self.kf.atr[0])
        if atr_val <= 1e-12:
            return

        h = float(self.kf.hurst[0])
        z = float(self.kf.z_score[0])
        vel = float(self.kf.velocity[0])
        h_trend = float(self.param("hurst_trend"))
        h_mr = float(self.param("hurst_mr"))
        z_trend = float(self.param("z_trend"))
        z_mr = float(self.param("z_mr"))

        pos = self.get_position()
        direction = 0

        if h >= h_trend:
            # Trending regime: follow Kalman innovation + positive velocity confirmation
            if z > z_trend and vel > 0:
                direction = 1
            elif z < -z_trend and vel < 0:
                direction = -1
        elif z_mr > 0 and h <= h_mr:
            # Choppy mean-reversion regime: fade extreme Kalman Z-score, take profit at level (z crosses 0)
            if pos > 0 and z >= 0:
                self.close_position("kalman_mr_tp_long")
                return
            if pos < 0 and z <= 0:
                self.close_position("kalman_mr_tp_short")
                return
            if z < -z_mr:
                direction = 1
            elif z > z_mr:
                direction = -1

        risk_pct = float(self.param("risk_pct"))
        lots = (
            self.atr_unit_size(atr_val, risk_pct)
            if risk_pct > 0
            else int(self.param("lots"))
        )
        self.trade_chandelier_signal(
            direction,
            lots,
            atr_val * float(self.param("stop_mult")),
            int(self.param("reentry_bars")),
        )
