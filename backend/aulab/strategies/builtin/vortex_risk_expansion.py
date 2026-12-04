"""Vortex directional flow confirmed by volatility expansion and ATR sizing."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class VortexRiskExpansionIndicator(bt.Indicator):
    """Vortex direction from adjacent-bar high/low movement."""

    lines = ("vi_plus", "vi_minus")
    params = (("period", 28),)

    def __init__(self) -> None:
        vm_plus = abs(self.data.high - self.data.low(-1))
        vm_minus = abs(self.data.low - self.data.high(-1))
        true_range = bt.ind.TrueRange(self.data)
        period = int(self.p.period)
        sum_range = bt.ind.SumN(true_range, period=period)
        self.lines.vi_plus = bt.ind.SumN(vm_plus, period=period) / bt.Max(sum_range, 1e-9)
        self.lines.vi_minus = bt.ind.SumN(vm_minus, period=period) / bt.Max(sum_range, 1e-9)


class VortexRiskExpansionStrategy(BaseGoldStrategy):
    strategy_id = "builtin_vortex_risk_expansion"
    strategy_name = "Vortex 方向流 + 波动扩张"
    category = "趋势跟踪"
    description = (
        "用 Vortex VI+ / VI- 衡量相邻 Bar 高低点的方向流，只有方向差刚越过门槛、"
        "短 ATR 达到长 ATR 的扩张条件且价格顺应宏观 EMA 时进场；仓位按 ATR 风险预算计算。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="vortex_period", label="Vortex 周期", type="int", default=28, min=10, max=60, step=2),
        ParamSpec(name="vi_diff", label="VI+/VI- 最小差值", type="float", default=0.12, min=0.02, max=0.4, step=0.02),
        ParamSpec(name="macro_ema", label="宏观趋势 EMA", type="int", default=150, min=50, max=300, step=10),
        ParamSpec(name="atr_fast", label="短周期 ATR", type="int", default=14, min=5, max=40),
        ParamSpec(name="atr_slow", label="长周期 ATR", type="int", default=48, min=20, max=120, step=4),
        ParamSpec(name="vol_exp_min", label="波动率扩张下限", type="float", default=0.85, min=0.5, max=1.5, step=0.05),
        ParamSpec(name="stop_atr", label="初始止损 ATR", type="float", default=2.5, min=1.0, max=6.0, step=0.25),
        ParamSpec(name="trail_atr", label="吊灯追踪 ATR", type="float", default=5.5, min=1.5, max=10.0, step=0.25),
        ParamSpec(name="risk_pct", label="每 ATR 权益风险(%)", type="float", default=0.25, min=0.05, max=1.0, step=0.05),
    )

    def on_init(self) -> None:
        self.vortex = VortexRiskExpansionIndicator(self.data, period=int(self.param("vortex_period")))
        self.macro = bt.ind.EMA(self.data.close, period=int(self.param("macro_ema")))
        self.atr_fast = bt.ind.ATR(self.data, period=int(self.param("atr_fast")))
        self.atr_slow = bt.ind.ATR(self.data, period=int(self.param("atr_slow")))
        self._last_pos_sign = 0
        self._peak = 0.0
        self._trough = 0.0
        self._stop_px: float | None = None

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        atr_fast = float(self.atr_fast[0])
        atr_slow = float(self.atr_slow[0])
        if atr_fast <= 1e-12 or atr_slow <= 1e-12 or len(self.vortex) < 2:
            return
        close = float(self.data.close[0])
        high = float(self.data.high[0])
        low = float(self.data.low[0])
        pos = self.get_position()
        side = 1 if pos > 0 else (-1 if pos < 0 else 0)
        if side != self._last_pos_sign:
            self._last_pos_sign = side
            if side > 0:
                self._peak = max(float(self.position.price), high)
                self._stop_px = float(self.position.price) - float(self.param("stop_atr")) * atr_fast
            elif side < 0:
                self._trough = min(float(self.position.price), low)
                self._stop_px = float(self.position.price) + float(self.param("stop_atr")) * atr_fast
            else:
                self._stop_px = None

        if side > 0 and self._stop_px is not None:
            if close <= self._stop_px or low <= self._stop_px:
                self.close_position("vortex long stop")
                return
            self._peak = max(self._peak, high)
            self._stop_px = max(self._stop_px, self._peak - float(self.param("trail_atr")) * atr_fast)
        elif side < 0 and self._stop_px is not None:
            if close >= self._stop_px or high >= self._stop_px:
                self.close_position("vortex short stop")
                return
            self._trough = min(self._trough, low)
            self._stop_px = min(self._stop_px, self._trough + float(self.param("trail_atr")) * atr_fast)

        if atr_fast < float(self.param("vol_exp_min")) * atr_slow:
            return
        vi_plus = float(self.vortex.vi_plus[0])
        vi_minus = float(self.vortex.vi_minus[0])
        vi_plus_prev = float(self.vortex.vi_plus[-1])
        vi_minus_prev = float(self.vortex.vi_minus[-1])
        threshold = float(self.param("vi_diff"))
        lots = self.atr_unit_size(atr_fast, float(self.param("risk_pct")))
        if (
            vi_plus - vi_minus > threshold
            and vi_plus_prev - vi_minus_prev <= threshold
            and close > float(self.macro[0])
            and side <= 0
        ):
            self.open_long(size=lots)
        elif (
            vi_minus - vi_plus > threshold
            and vi_minus_prev - vi_plus_prev <= threshold
            and close < float(self.macro[0])
            and side >= 0
        ):
            self.open_short(size=lots)
