"""Netting dual-engine strategy combining RSRS timing and Keltner breakout."""

import backtrader as bt
import numpy as np

from aulab.sdk import BaseGoldStrategy, ParamSpec
from aulab.strategies.builtin.rsrs_timing import RsrsRegression


class RsrsKeltnerDualStrategy(BaseGoldStrategy):
    strategy_id = "builtin_rsrs_keltner_dual"
    strategy_name = "RSRS + Keltner 双引擎净持仓组合"
    category = "趋势跟踪"
    description = (
        "将近乎零相关的 RSRS 结构择时与 Keltner 通道突破运行在同一净持仓状态机内，"
        "各自独立核算止损与信号后再汇总为净目标手数统一下单，"
        "反向信号自动内部对冲、降低手续费与回撤。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="rsrs_lots", label="RSRS 子引擎手数", type="int", default=1, min=1, max=50),
        ParamSpec(name="keltner_lots", label="Keltner 子引擎手数", type="int", default=1, min=1, max=50),
        ParamSpec(name="rsrs_period", label="RSRS 回归窗口", type="int", default=18, min=3, max=100),
        ParamSpec(name="rsrs_history", label="RSRS 标准化窗口", type="int", default=200, min=3, max=1500),
        ParamSpec(name="rsrs_threshold", label="RSRS 多空阈值", type="float", default=0.55, min=0.05, max=4.0, step=0.05),
        ParamSpec(name="rsrs_atr_period", label="RSRS ATR 周期", type="int", default=14, min=2, max=100),
        ParamSpec(name="rsrs_atr_stop", label="RSRS ATR 止损倍数(0禁用)", type="float", default=4.5, min=0.0, max=10.0, step=0.5),
        ParamSpec(name="keltner_period", label="Keltner 均线周期", type="int", default=20, min=2, max=200),
        ParamSpec(name="keltner_atr_period", label="Keltner ATR 周期", type="int", default=15, min=2, max=100),
        ParamSpec(name="channel_mult", label="通道半宽 ATR 倍数", type="float", default=2.75, min=0.1, max=8.0, step=0.1),
        ParamSpec(name="stop_mult", label="吊灯回撤 ATR 倍数", type="float", default=5.5, min=0.5, max=10.0, step=0.25),
        ParamSpec(name="reentry_bars", label="Keltner 重入冷却根数", type="int", default=10, min=0, max=200),
    )

    def on_init(self) -> None:
        self.rsrs = RsrsRegression(self.data, period=int(self.param("rsrs_period")))
        self.rsrs_atr = bt.ind.ATR(self.data, period=int(self.param("rsrs_atr_period")))
        mid = bt.ind.SMA(self.data.close, period=int(self.param("keltner_period")))
        self.keltner_atr = bt.ind.ATR(self.data, period=int(self.param("keltner_atr_period")))
        half_w = self.keltner_atr * float(self.param("channel_mult"))
        self.k_upper = mid + half_w
        self.k_lower = mid - half_w

        # Virtual RSRS sub-engine state (Next-Bar Open aligned)
        self._r_pos: int = 0
        self._r_target: int = 0
        self._r_entry_px: float = 0.0
        self._r_blocked: int = 0

        # Virtual Keltner sub-engine state (Next-Bar Open aligned)
        self._k_pos: int = 0
        self._k_target: int = 0
        self._k_peak_close: float | None = None
        self._k_exit_bar: dict[int, int] = {}

    def _step_rsrs(self, open_px: float, close_px: float) -> None:
        if self._r_target != self._r_pos:
            self._r_pos = self._r_target
            self._r_entry_px = open_px if self._r_pos != 0 else 0.0

        stop_mult = float(self.param("rsrs_atr_stop"))
        if self._r_pos != 0 and stop_mult > 0:
            dist = float(self.rsrs_atr[0]) * stop_mult
            hit = (
                (close_px <= self._r_entry_px - dist)
                if self._r_pos > 0
                else (close_px >= self._r_entry_px + dist)
            )
            if hit:
                self._r_blocked = self._r_pos
                self._r_target = 0
                return

        n = int(self.param("rsrs_history"))
        if len(self.data) < self.rsrs.p.period + n:
            return
        slopes = np.array(self.rsrs.beta.get(size=n))
        vols = np.array(self.rsrs.volatility.get(size=n))
        if not (np.isfinite(slopes[-1]) and np.isfinite(vols[-1])):
            return
        valid = np.isfinite(slopes) & np.isfinite(vols)
        if np.count_nonzero(valid) < max(3, n // 2):
            return
        vb, vv = slopes[valid], vols[valid]
        sigma = vb.std()
        if sigma <= 1e-12:
            return
        z = (slopes[-1] - vb.mean()) / sigma
        rank = (
            np.count_nonzero(vv < vols[-1]) + (np.count_nonzero(vv == vols[-1]) + 1) / 2
        ) / len(vv)
        score = z * slopes[-1] * self.rsrs.r_squared[0] ** (2.0 * rank)
        thr = float(self.param("rsrs_threshold"))
        if abs(score) <= thr:
            self._r_blocked = 0
            return
        if score > thr and self._r_pos <= 0 and self._r_blocked != 1:
            self._r_blocked = 0
            self._r_target = 1
        elif score < -thr and self._r_pos >= 0 and self._r_blocked != -1:
            self._r_blocked = 0
            self._r_target = -1

    def _step_keltner(self, open_px: float, close_px: float) -> None:
        if self._k_target != self._k_pos:
            self._k_pos = self._k_target
            self._k_peak_close = open_px if self._k_pos != 0 else None

        if self._k_pos != 0:
            if self._k_peak_close is None:
                self._k_peak_close = close_px
            elif self._k_pos > 0:
                self._k_peak_close = max(self._k_peak_close, close_px)
            else:
                self._k_peak_close = min(self._k_peak_close, close_px)

            stop_dist = float(self.keltner_atr[0]) * float(self.param("stop_mult"))
            retreat = self._k_pos * (self._k_peak_close - close_px)
            if retreat > 0 and retreat >= stop_dist:
                self._k_exit_bar[self._k_pos] = len(self.data)
                self._k_target = 0
                return

        direction = 0
        if close_px > float(self.k_upper[0]):
            direction = 1
        elif close_px < float(self.k_lower[0]):
            direction = -1

        if not direction or direction * self._k_pos > 0:
            return

        reentry = int(self.param("reentry_bars"))
        exit_bar = self._k_exit_bar.get(direction)
        if exit_bar is not None and len(self.data) - exit_bar <= reentry:
            if len(self.data) <= reentry:
                return
            if direction > 0 and close_px <= max(self.data.high.get(ago=-1, size=reentry)):
                return
            if direction < 0 and close_px >= min(self.data.low.get(ago=-1, size=reentry)):
                return

        self._k_target = direction

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        open_px = float(self.data.open[0])
        close_px = float(self.data.close[0])
        self._step_rsrs(open_px, close_px)
        self._step_keltner(open_px, close_px)

        target = (
            self._r_target * int(self.param("rsrs_lots"))
            + self._k_target * int(self.param("keltner_lots"))
        )
        self.set_target_position(target, f"R({self._r_target})+K({self._k_target})")
