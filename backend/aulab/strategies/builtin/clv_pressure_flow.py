"""CLV 聪明钱买压流突破 — 基于蜡烛收盘位置值与振幅加权的盘口主动买卖压流因子。"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class ClvPressureIndicator(bt.Indicator):
    """ATR-normalized Close-Location-Value (CLV) accumulation flow EMA."""

    lines = ("flow",)
    params = (("smooth_period", 16), ("atr_period", 14))

    def __init__(self) -> None:
        self.atr = bt.indicators.ATR(self.data, period=int(self.p.atr_period))
        self._alpha = 2.0 / (max(2, int(self.p.smooth_period)) + 1.0)
        self._flow = 0.0
        self._ready = False
        self.addminperiod(max(int(self.p.atr_period), int(self.p.smooth_period)) + 1)

    def next(self) -> None:
        h = float(self.data.high[0])
        l_px = float(self.data.low[0])
        c = float(self.data.close[0])
        atr_v = max(float(self.atr[0]), 1e-9)
        rng = h - l_px
        clv = ((c - l_px) - (h - c)) / rng if rng > 1e-9 else 0.0
        raw = clv * (rng / atr_v)
        if not self._ready:
            self._flow = raw
            self._ready = True
        else:
            self._flow = self._alpha * raw + (1.0 - self._alpha) * self._flow
        self.lines.flow[0] = self._flow


class ClvPressureFlowStrategy(BaseGoldStrategy):
    strategy_id = "builtin_clv_pressure_flow"
    strategy_name = "CLV 聪明钱买压流突破"
    category = "趋势跟踪"
    description = (
        "不依赖传统均线或通道突破，而是逐根提取每根 K 线的收盘位置值 CLV = ((C-L)-(H-C))/(H-L) "
        "并按 ATR 标准化振幅加权平滑，量化机构主动买盘/卖盘净推动力；"
        "当净买压流突破阈值且顺应宏观 EMA 方向时建仓，配合 ATR 止损与吊灯追踪出场。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="flow_period", label="买压流 EMA 周期", type="int", default=16, min=5, max=48, step=1),
        ParamSpec(name="flow_threshold", label="买压流突破阈值", type="float", default=0.25, min=0.05, max=0.8, step=0.05),
        ParamSpec(name="macro_ema", label="宏观趋势 EMA", type="int", default=150, min=50, max=300, step=10),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60, step=1),
        ParamSpec(name="stop_atr", label="初始止损 ATR", type="float", default=2.5, min=1.0, max=6.0, step=0.25),
        ParamSpec(name="trail_atr", label="吊灯追踪 ATR", type="float", default=5.5, min=1.5, max=10.0, step=0.25),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        self.clv_ind = ClvPressureIndicator(
            self.data,
            smooth_period=int(self.param("flow_period")),
            atr_period=int(self.param("atr_period")),
        )
        self.macro = bt.indicators.EMA(self.data.close, period=int(self.param("macro_ema")))
        self.atr = self.clv_ind.atr

        self._last_pos_sign = 0
        self._peak = 0.0
        self._trough = 0.0
        self._stop_px: float | None = None

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return

        atr_val = float(self.atr[0])
        if atr_val <= 1e-12 or len(self.clv_ind) < 2:
            return

        close_px = float(self.data.close[0])
        high_px = float(self.data.high[0])
        low_px = float(self.data.low[0])
        stop_m = float(self.param("stop_atr"))
        trail_m = float(self.param("trail_atr"))

        pos = self.get_position()
        pos_sign = 1 if pos > 0 else (-1 if pos < 0 else 0)
        if pos_sign != self._last_pos_sign:
            self._last_pos_sign = pos_sign
            if pos_sign > 0:
                entry = float(self.position.price)
                self._peak = max(entry, high_px)
                self._stop_px = entry - stop_m * atr_val
            elif pos_sign < 0:
                entry = float(self.position.price)
                self._trough = min(entry, low_px)
                self._stop_px = entry + stop_m * atr_val
            else:
                self._stop_px = None

        if pos_sign > 0 and self._stop_px is not None:
            if close_px <= self._stop_px:
                self.close_position(f"clv_long_stop @ {self._stop_px:.2f}")
                return
            self._peak = max(self._peak, high_px)
            self._stop_px = max(self._stop_px, self._peak - trail_m * atr_val)
        elif pos_sign < 0 and self._stop_px is not None:
            if close_px >= self._stop_px:
                self.close_position(f"clv_short_stop @ {self._stop_px:.2f}")
                return
            self._trough = min(self._trough, low_px)
            self._stop_px = min(self._stop_px, self._trough + trail_m * atr_val)

        flow_now = float(self.clv_ind.flow[0])
        flow_prev = float(self.clv_ind.flow[-1])
        th = float(self.param("flow_threshold"))
        macro_px = float(self.macro[0])
        lots = int(self.param("lots"))

        if flow_now > th and flow_prev <= th and close_px > macro_px:
            if pos_sign <= 0:
                self.open_long(size=lots)
                self.log(f"CLV 买压流向上突破 ({flow_now:.2f} > {th:.2f})")
        elif flow_now < -th and flow_prev >= -th and close_px < macro_px:
            if pos_sign >= 0:
                self.open_short(size=lots)
                self.log(f"CLV 卖压流向下突破 ({flow_now:.2f} < -{th:.2f})")
