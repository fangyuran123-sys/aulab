"""黄金非对称偏度 CTA — 利用黄金多头长趋势/空头快跌的非对称结构设计多空差异化通道与止盈追踪。"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class GoldSkewCtaStrategy(BaseGoldStrategy):
    strategy_id = "builtin_gold_skew_cta"
    strategy_name = "黄金非对称偏度 CTA"
    category = "趋势跟踪"
    description = (
        "针对黄金避险资产天然的「慢涨长牛、急跌快抽」非对称偏度特性："
        "多头采用更敏捷的突破周期与更宽的吊灯追踪以吃满长波段；"
        "空头提高破位门槛并收紧止损与追踪倍数，同时以短/长 ATR 波动比过滤极端盘整与情绪尖刺。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="long_breakout", label="多头突破周期", type="int", default=20, min=8, max=72, step=2),
        ParamSpec(name="short_breakout", label="空头破位周期", type="int", default=55, min=16, max=120, step=5),
        ParamSpec(name="macro_ema", label="宏观趋势 EMA", type="int", default=120, min=40, max=300, step=10),
        ParamSpec(name="atr_fast", label="短周期 ATR", type="int", default=14, min=5, max=40, step=1),
        ParamSpec(name="atr_slow", label="长周期 ATR", type="int", default=60, min=20, max=150, step=5),
        ParamSpec(name="vol_ratio_min", label="波动率比下限", type="float", default=0.65, min=0.3, max=1.2, step=0.05),
        ParamSpec(name="vol_ratio_max", label="波动率比上限", type="float", default=1.85, min=1.2, max=3.5, step=0.05),
        ParamSpec(name="long_stop_atr", label="多头止损 ATR", type="float", default=2.5, min=1.0, max=6.0, step=0.25),
        ParamSpec(name="long_trail_atr", label="多头吊灯 ATR", type="float", default=6.2, min=2.0, max=10.0, step=0.2),
        ParamSpec(name="short_stop_atr", label="空头止损 ATR", type="float", default=2.0, min=1.0, max=5.0, step=0.25),
        ParamSpec(name="short_trail_atr", label="空头吊灯 ATR", type="float", default=3.6, min=1.5, max=8.0, step=0.2),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        self.hh_long = bt.indicators.Highest(self.data.high(-1), period=int(self.param("long_breakout")))
        self.ll_short = bt.indicators.Lowest(self.data.low(-1), period=int(self.param("short_breakout")))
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
        if atr_f <= 1e-12 or atr_s <= 1e-12:
            return

        close_px = float(self.data.close[0])
        high_px = float(self.data.high[0])
        low_px = float(self.data.low[0])

        pos = self.get_position()
        pos_sign = 1 if pos > 0 else (-1 if pos < 0 else 0)
        if pos_sign != self._last_pos_sign:
            self._last_pos_sign = pos_sign
            if pos_sign > 0:
                entry = float(self.position.price)
                self._peak = max(entry, high_px)
                self._stop_px = entry - float(self.param("long_stop_atr")) * atr_f
            elif pos_sign < 0:
                entry = float(self.position.price)
                self._trough = min(entry, low_px)
                self._stop_px = entry + float(self.param("short_stop_atr")) * atr_f
            else:
                self._stop_px = None

        if pos_sign > 0 and self._stop_px is not None:
            if close_px <= self._stop_px or low_px <= self._stop_px:
                self.close_position(f"skew_long_stop @ {self._stop_px:.2f}")
                return
            self._peak = max(self._peak, high_px)
            self._stop_px = max(self._stop_px, self._peak - float(self.param("long_trail_atr")) * atr_f)
        elif pos_sign < 0 and self._stop_px is not None:
            if close_px >= self._stop_px or high_px >= self._stop_px:
                self.close_position(f"skew_short_stop @ {self._stop_px:.2f}")
                return
            self._trough = min(self._trough, low_px)
            self._stop_px = min(self._stop_px, self._trough + float(self.param("short_trail_atr")) * atr_f)

        vol_ratio = atr_f / atr_s
        if not (float(self.param("vol_ratio_min")) <= vol_ratio <= float(self.param("vol_ratio_max"))):
            return

        if len(self.macro) <= 12:
            return
        macro_now = float(self.macro[0])
        lots = int(self.param("lots"))

        if close_px > float(self.hh_long[0]) and close_px > macro_now and macro_now > float(self.macro[-6]):
            if pos_sign <= 0:
                self.open_long(size=lots)
                self.log(f"非对称多头突破 > {float(self.hh_long[0]):.2f} (VR={vol_ratio:.2f})")
        elif close_px < float(self.ll_short[0]) and close_px < macro_now and macro_now < float(self.macro[-12]):
            if pos_sign >= 0:
                self.open_short(size=lots)
                self.log(f"非对称空头破位 < {float(self.ll_short[0]):.2f} (VR={vol_ratio:.2f})")
