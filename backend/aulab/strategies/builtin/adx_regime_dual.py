"""Dual-leg market regime strategy: ADX Z-score mean reversion + Donchian trend breakout."""

import backtrader as bt
import numpy as np

from aulab.sdk import BaseGoldStrategy, ParamSpec


class AdxRegimeDualStrategy(BaseGoldStrategy):
    strategy_id = "builtin_adx_regime_dual"
    strategy_name = "ADX 双腿状态切换 (回归+突破)"
    category = "趋势跟踪"
    description = (
        "用 ADX 与 DI 差值识别震荡与趋势环境并拆分为两条独立虚拟子腿："
        "低 ADX 震荡期以 Z-score 偏离做均值回归（配 ATR 追踪/时间止损），"
        "高 ADX 趋势期顺 EMA 用唐奇安通道突破跟随（配 ATR 吊灯），"
        "两条腿独立核算后通过净持仓状态机统一下单。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="adx_period", label="ADX/DMI 周期", type="int", default=14, min=5, max=50, step=1),
        ParamSpec(name="adx_mr_max", label="震荡回归 ADX 上限", type="float", default=20.0, min=10.0, max=35.0, step=1.0),
        ParamSpec(name="adx_trend_min", label="趋势突破 ADX 下限", type="float", default=25.0, min=15.0, max=50.0, step=1.0),
        ParamSpec(name="di_diff_min", label="趋势最小 DI 差值", type="float", default=5.0, min=0.0, max=25.0, step=1.0),
        ParamSpec(name="ema_period", label="趋势顺势 EMA 周期", type="int", default=50, min=10, max=200, step=5),
        ParamSpec(name="donchian_period", label="唐奇安突破周期", type="int", default=30, min=5, max=120, step=1),
        ParamSpec(name="z_period", label="Z-score 回归窗口", type="int", default=20, min=10, max=100, step=1),
        ParamSpec(name="z_entry", label="Z-score 入场阈值", type="float", default=2.4, min=0.8, max=4.0, step=0.1),
        ParamSpec(name="z_exit", label="Z-score 回归平仓阈值", type="float", default=0.3, min=0.0, max=1.5, step=0.1),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60, step=1),
        ParamSpec(name="mr_stop_atr", label="回归腿止损 ATR", type="float", default=2.0, min=0.5, max=6.0, step=0.25),
        ParamSpec(name="mr_trail_atr", label="回归腿追踪 ATR", type="float", default=1.5, min=0.5, max=6.0, step=0.25),
        ParamSpec(name="trend_trail_atr", label="趋势腿吊灯 ATR", type="float", default=5.5, min=1.0, max=10.0, step=0.25),
        ParamSpec(name="max_hold_bars", label="时间止损(根,0禁用)", type="int", default=36, min=0, max=300, step=4),
        ParamSpec(name="mr_lots", label="均值回归腿手数(0关)", type="int", default=1, min=0, max=50, step=1),
        ParamSpec(name="trend_lots", label="趋势突破腿手数(0关)", type="int", default=1, min=0, max=50, step=1),
    )

    def on_init(self) -> None:
        self.dmi = bt.ind.DirectionalMovementIndex(self.data, period=int(self.param("adx_period")))
        self.ema = bt.ind.EMA(self.data.close, period=int(self.param("ema_period")))
        self.atr = bt.ind.ATR(self.data, period=int(self.param("atr_period")))
        dc_period = int(self.param("donchian_period"))
        self.dc_high = bt.ind.Highest(self.data.high(-1), period=dc_period)
        self.dc_low = bt.ind.Lowest(self.data.low(-1), period=dc_period)

        # Virtual mean-reversion sub-engine state (Next-Bar Open aligned)
        self._mr_pos: int = 0
        self._mr_target: int = 0
        self._mr_entry_px: float = 0.0
        self._mr_peak: float = 0.0
        self._mr_trough: float = 0.0
        self._mr_bars_held: int = 0

        # Virtual trend-breakout sub-engine state (Next-Bar Open aligned)
        self._trend_pos: int = 0
        self._trend_target: int = 0
        self._trend_entry_px: float = 0.0
        self._trend_peak: float = 0.0
        self._trend_trough: float = 0.0
        self._trend_bars_held: int = 0

    def _compute_z_score(self) -> float | None:
        z_period = int(self.param("z_period"))
        if len(self.data) < z_period:
            return None
        closes = np.array(self.data.close.get(size=z_period), dtype=float)
        if len(closes) < z_period or not np.all(np.isfinite(closes)):
            return None
        std = float(closes.std(ddof=0))
        if std <= 1e-12:
            return None
        return (float(closes[-1]) - float(closes.mean())) / std

    def _step_mr(
        self,
        open_px: float,
        high_px: float,
        low_px: float,
        close_px: float,
        atr_val: float,
        adx_val: float,
        z_val: float | None,
    ) -> None:
        if self._mr_target != self._mr_pos:
            self._mr_pos = self._mr_target
            if self._mr_pos != 0:
                self._mr_entry_px = open_px
                self._mr_peak = max(open_px, high_px)
                self._mr_trough = min(open_px, low_px)
                self._mr_bars_held = 1
            else:
                self._mr_entry_px = 0.0
                self._mr_peak = 0.0
                self._mr_trough = 0.0
                self._mr_bars_held = 0
        elif self._mr_pos != 0:
            self._mr_bars_held += 1
            self._mr_peak = max(self._mr_peak, high_px)
            self._mr_trough = min(self._mr_trough, low_px)

        if int(self.param("mr_lots")) <= 0:
            self._mr_target = 0
            return

        if self._mr_pos != 0:
            max_hold = int(self.param("max_hold_bars"))
            if max_hold > 0 and self._mr_bars_held >= max_hold:
                self._mr_target = 0
                return

            stop_dist = atr_val * float(self.param("mr_stop_atr"))
            trail_dist = atr_val * float(self.param("mr_trail_atr"))
            z_exit = float(self.param("z_exit"))

            if self._mr_pos > 0:
                hard_stop = self._mr_entry_px - stop_dist
                trail_stop = (
                    self._mr_peak - trail_dist
                    if (self._mr_peak - self._mr_entry_px) >= 0.8 * atr_val
                    else hard_stop
                )
                if close_px <= max(hard_stop, trail_stop) or (z_val is not None and z_val >= -z_exit):
                    self._mr_target = 0
                    return
            else:
                hard_stop = self._mr_entry_px + stop_dist
                trail_stop = (
                    self._mr_trough + trail_dist
                    if (self._mr_entry_px - self._mr_trough) >= 0.8 * atr_val
                    else hard_stop
                )
                if close_px >= min(hard_stop, trail_stop) or (z_val is not None and z_val <= z_exit):
                    self._mr_target = 0
                    return
            return

        if z_val is None or adx_val > float(self.param("adx_mr_max")):
            return
        z_entry = float(self.param("z_entry"))
        if z_val <= -z_entry:
            self._mr_target = 1
        elif z_val >= z_entry:
            self._mr_target = -1

    def _step_trend(
        self,
        open_px: float,
        high_px: float,
        low_px: float,
        close_px: float,
        atr_val: float,
        adx_val: float,
        plus_di: float,
        minus_di: float,
    ) -> None:
        if self._trend_target != self._trend_pos:
            self._trend_pos = self._trend_target
            if self._trend_pos != 0:
                self._trend_entry_px = open_px
                self._trend_peak = max(open_px, high_px)
                self._trend_trough = min(open_px, low_px)
                self._trend_bars_held = 1
            else:
                self._trend_entry_px = 0.0
                self._trend_peak = 0.0
                self._trend_trough = 0.0
                self._trend_bars_held = 0
        elif self._trend_pos != 0:
            self._trend_bars_held += 1
            self._trend_peak = max(self._trend_peak, high_px)
            self._trend_trough = min(self._trend_trough, low_px)

        if int(self.param("trend_lots")) <= 0:
            self._trend_target = 0
            return

        if self._trend_pos != 0:
            max_hold = int(self.param("max_hold_bars"))
            if max_hold > 0 and self._trend_bars_held >= max_hold:
                unrealized = (close_px - self._trend_entry_px) * self._trend_pos
                if unrealized <= 0:
                    self._trend_target = 0
                    return

            trail_dist = atr_val * float(self.param("trend_trail_atr"))
            if self._trend_pos > 0 and close_px <= self._trend_peak - trail_dist:
                self._trend_target = 0
                return
            if self._trend_pos < 0 and close_px >= self._trend_trough + trail_dist:
                self._trend_target = 0
                return
            return

        if adx_val < float(self.param("adx_trend_min")):
            return
        if abs(plus_di - minus_di) < float(self.param("di_diff_min")):
            return

        ema_val = float(self.ema[0])
        if plus_di > minus_di and close_px > ema_val and close_px > float(self.dc_high[0]):
            self._trend_target = 1
        elif minus_di > plus_di and close_px < ema_val and close_px < float(self.dc_low[0]):
            self._trend_target = -1

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        atr_val = float(self.atr[0])
        if atr_val <= 1e-12:
            return

        adx_val = float(self.dmi.adx[0])
        plus_di = float(self.dmi.plusDI[0])
        minus_di = float(self.dmi.minusDI[0])
        if not (np.isfinite(adx_val) and np.isfinite(plus_di) and np.isfinite(minus_di)):
            return

        open_px = float(self.data.open[0])
        high_px = float(self.data.high[0])
        low_px = float(self.data.low[0])
        close_px = float(self.data.close[0])
        z_val = self._compute_z_score()

        self._step_mr(open_px, high_px, low_px, close_px, atr_val, adx_val, z_val)
        self._step_trend(open_px, high_px, low_px, close_px, atr_val, adx_val, plus_di, minus_di)

        target = (
            self._mr_target * int(self.param("mr_lots"))
            + self._trend_target * int(self.param("trend_lots"))
        )
        self.set_target_position(target, f"MR({self._mr_target})+TR({self._trend_target})")
