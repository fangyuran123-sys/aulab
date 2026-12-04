"""Vortex 涡流方向 + 波动率扩张 — 经典 VI+/VI- 方向动量突破叠加短/长波动率扩张过滤。"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class VortexIndicator(bt.Indicator):
    """Standard Vortex Indicator (VI+, VI-) measuring positive/negative directional vortex flow."""

    lines = ("vi_plus", "vi_minus")
    params = (("period", 28),)

    def __init__(self) -> None:
        vm_plus = abs(self.data.high - self.data.low(-1))
        vm_minus = abs(self.data.low - self.data.high(-1))
        tr = bt.indicators.TrueRange(self.data)
        p = int(self.p.period)
        sum_tr = bt.indicators.SumN(tr, period=p)
        self.lines.vi_plus = bt.indicators.SumN(vm_plus, period=p) / bt.Max(sum_tr, 1e-9)
        self.lines.vi_minus = bt.indicators.SumN(vm_minus, period=p) / bt.Max(sum_tr, 1e-9)


class VortexVolExpansionStrategy(BaseGoldStrategy):
    strategy_id = "builtin_vortex_vol_expansion"
    strategy_name = "Vortex 涡流 + 波动率扩张"
    category = "趋势跟踪"
    description = (
        "以 Vortex 涡流指标（VI+ / VI-）衡量相邻 K 线高低点跨度方向流，当净涡流差突破阈值且"
        "短/长周期 ATR 比值确认波动率处于扩张区间、方向与宏观 EMA 一致时顺势建仓，配合 ATR 吊灯追踪止盈。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="vortex_period", label="Vortex 周期", type="int", default=28, min=10, max=60, step=2),
        ParamSpec(name="vi_diff", label="VI+/VI- 最小差值", type="float", default=0.12, min=0.02, max=0.4, step=0.02),
        ParamSpec(name="macro_ema", label="宏观趋势 EMA", type="int", default=150, min=50, max=300, step=10),
        ParamSpec(name="atr_fast", label="短周期 ATR", type="int", default=14, min=5, max=40, step=1),
        ParamSpec(name="atr_slow", label="长周期 ATR", type="int", default=48, min=20, max=120, step=4),
        ParamSpec(name="vol_exp_min", label="波动率扩张下限", type="float", default=0.85, min=0.5, max=1.5, step=0.05),
        ParamSpec(name="stop_atr", label="初始止损 ATR", type="float", default=2.5, min=1.0, max=6.0, step=0.25),
        ParamSpec(name="trail_atr", label="吊灯追踪 ATR", type="float", default=5.5, min=1.5, max=10.0, step=0.25),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        self.vortex = VortexIndicator(self.data, period=int(self.param("vortex_period")))
        self.macro = bt.indicators.EMA(self.data.close, period=int(self.param("macro_ema")))
        self.atr_fast = bt.indicators.ATR(self.data, period=int(self.param("atr_fast")))
        self.atr_slow = bt.indicators.ATR(self.data, period=int(self.param("atr_slow")))

        self._last_pos_sign = 0
        self._peak = 0.0
        self._trough = 0.0
        self._stop_px: float | None = None

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return

        atr_f = float(self.atr_fast[0])
        atr_s = float(self.atr_slow[0])
        if atr_f <= 1e-12 or atr_s <= 1e-12 or len(self.vortex) < 2:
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
                self._stop_px = entry - stop_m * atr_f
            elif pos_sign < 0:
                entry = float(self.position.price)
                self._trough = min(entry, low_px)
                self._stop_px = entry + stop_m * atr_f
            else:
                self._stop_px = None

        if pos_sign > 0 and self._stop_px is not None:
            if close_px <= self._stop_px or low_px <= self._stop_px:
                self.close_position(f"vortex_long_stop @ {self._stop_px:.2f}")
                return
            self._peak = max(self._peak, high_px)
            self._stop_px = max(self._stop_px, self._peak - trail_m * atr_f)
        elif pos_sign < 0 and self._stop_px is not None:
            if close_px >= self._stop_px or high_px >= self._stop_px:
                self.close_position(f"vortex_short_stop @ {self._stop_px:.2f}")
                return
            self._trough = min(self._trough, low_px)
            self._stop_px = min(self._stop_px, self._trough + trail_m * atr_f)

        if atr_f < float(self.param("vol_exp_min")) * atr_s:
            return

        vip_now = float(self.vortex.vi_plus[0])
        vim_now = float(self.vortex.vi_minus[0])
        vip_prev = float(self.vortex.vi_plus[-1])
        vim_prev = float(self.vortex.vi_minus[-1])
        diff_th = float(self.param("vi_diff"))
        macro_px = float(self.macro[0])
        lots = int(self.param("lots"))

        if (vip_now - vim_now) > diff_th and (vip_prev - vim_prev) <= diff_th and close_px > macro_px:
            if pos_sign <= 0:
                self.open_long(size=lots)
                self.log(f"Vortex 多头涡流扩张 (VI+={vip_now:.2f}, VI-={vim_now:.2f})")
        elif (vim_now - vip_now) > diff_th and (vim_prev - vip_prev) <= diff_th and close_px < macro_px:
            if pos_sign >= 0:
                self.open_short(size=lots)
                self.log(f"Vortex 空头涡流扩张 (VI-={vim_now:.2f}, VI+={vip_now:.2f})")
