"""滚动机构 VWAP 通道突破 — 滚动 4 日成交量加权均价成本带突破 + 宏观过滤 + ATR 吊灯。"""

import math

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class RollingVwapIndicator(bt.Indicator):
    """Rolling N-bar VWAP and volume-weighted standard deviation (no weekly reset gap)."""

    lines = ("vwap", "vstd")
    params = (("period", 96),)

    def __init__(self) -> None:
        self._p = max(2, int(self.p.period))
        self.addminperiod(self._p)
        self._buf: list[tuple[float, float, float]] = []
        self._sw = 0.0
        self._swp = 0.0
        self._swp2 = 0.0

    def next(self) -> None:
        tp = (float(self.data.high[0]) + float(self.data.low[0]) + float(self.data.close[0])) / 3.0
        w = max(float(self.data.volume[0]), 1.0)
        wp = w * tp
        wp2 = wp * tp

        self._buf.append((w, wp, wp2))
        self._sw += w
        self._swp += wp
        self._swp2 += wp2

        if len(self._buf) > self._p:
            ow, owp, owp2 = self._buf.pop(0)
            self._sw -= ow
            self._swp -= owp
            self._swp2 -= owp2

        mean = self._swp / max(self._sw, 1e-9)
        var = max(0.0, self._swp2 / max(self._sw, 1e-9) - mean * mean)
        self.lines.vwap[0] = mean
        self.lines.vstd[0] = math.sqrt(var)


class RollingVwapBandStrategy(BaseGoldStrategy):
    strategy_id = "builtin_rolling_vwap_band"
    strategy_name = "滚动机构 VWAP 通道突破"
    category = "趋势跟踪"
    description = (
        "计算滚动 4 日（96 根 1h）机构成交量加权均价（Rolling VWAP）及成交量加权标准差通道，"
        "避免自然周锚定周一重置跳空；当价格伴随 VWAP 抬升有效突破成本带上沿且顺应宏观 EMA(200) 时顺势入场，"
        "采用 ATR 止损与吊灯追踪守护波段利润。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="vwap_period", label="滚动 VWAP 周期", type="int", default=96, min=24, max=240, step=12),
        ParamSpec(name="band_mult", label="通道标准差倍数", type="float", default=1.2, min=0.5, max=3.0, step=0.1),
        ParamSpec(name="slope_bars", label="VWAP 斜率回看根数", type="int", default=6, min=1, max=24, step=1),
        ParamSpec(name="macro_ema", label="宏观趋势 EMA", type="int", default=200, min=60, max=400, step=20),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60, step=1),
        ParamSpec(name="stop_atr", label="初始止损 ATR", type="float", default=2.5, min=1.0, max=6.0, step=0.25),
        ParamSpec(name="trail_atr", label="吊灯追踪 ATR", type="float", default=5.5, min=1.5, max=10.0, step=0.25),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        self.rvwap = RollingVwapIndicator(self.data, period=int(self.param("vwap_period")))
        self.macro = bt.indicators.EMA(self.data.close, period=int(self.param("macro_ema")))
        self.atr = bt.indicators.ATR(self.data, period=int(self.param("atr_period")))

        self._last_pos_sign = 0
        self._peak = 0.0
        self._trough = 0.0
        self._stop_px: float | None = None

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return

        atr_val = float(self.atr[0])
        slope_n = int(self.param("slope_bars"))
        if atr_val <= 1e-12 or len(self.rvwap) <= slope_n:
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
            if close_px <= self._stop_px or low_px <= self._stop_px:
                self.close_position(f"rvwap_long_stop @ {self._stop_px:.2f}")
                return
            self._peak = max(self._peak, high_px)
            self._stop_px = max(self._stop_px, self._peak - trail_m * atr_val)
        elif pos_sign < 0 and self._stop_px is not None:
            if close_px >= self._stop_px or high_px >= self._stop_px:
                self.close_position(f"rvwap_short_stop @ {self._stop_px:.2f}")
                return
            self._trough = min(self._trough, low_px)
            self._stop_px = min(self._stop_px, self._trough + trail_m * atr_val)

        vwap_now = float(self.rvwap.vwap[0])
        vwap_prev = float(self.rvwap.vwap[-slope_n])
        band = max(float(self.rvwap.vstd[0]), atr_val) * float(self.param("band_mult"))
        macro_px = float(self.macro[0])
        lots = int(self.param("lots"))

        if close_px > vwap_now + band and close_px > macro_px and vwap_now > vwap_prev:
            if pos_sign <= 0:
                self.open_long(size=lots)
                self.log(f"机构 VWAP 上轨突破 > {vwap_now + band:.2f}")
        elif close_px < vwap_now - band and close_px < macro_px and vwap_now < vwap_prev:
            if pos_sign >= 0:
                self.open_short(size=lots)
                self.log(f"机构 VWAP 下轨突破 < {vwap_now - band:.2f}")
