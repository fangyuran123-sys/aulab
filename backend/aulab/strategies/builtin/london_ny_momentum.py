"""欧美核心时段动量延续 — 伦敦/纽约主力流动性窗口突破 + 宏观斜率 + ATR 吊灯追踪。"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class LondonNyMomentumStrategy(BaseGoldStrategy):
    strategy_id = "builtin_london_ny_momentum"
    strategy_name = "欧美核心时段动量延续"
    category = "日内突破"
    description = (
        "聚焦黄金全球流动性最充沛的伦敦开盘至纽约主力时段（默认 UTC 07:00–16:00），"
        "过滤亚盘低波噪音；在宏观 EMA 斜率确认主方向的前提下，捕捉 N 根突破延续行情，"
        "并配合初始 ATR 硬止损与宽幅吊灯追踪吃满多日大波段。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="start_hour_utc", label="窗口开始小时(UTC)", type="int", default=7, min=0, max=23, step=1),
        ParamSpec(name="end_hour_utc", label="窗口结束小时(UTC)", type="int", default=16, min=0, max=23, step=1),
        ParamSpec(name="breakout_period", label="突破回看根数", type="int", default=12, min=4, max=72, step=2),
        ParamSpec(name="macro_ema", label="宏观趋势 EMA", type="int", default=120, min=40, max=300, step=10),
        ParamSpec(name="slope_bars", label="EMA 斜率回看根数", type="int", default=6, min=1, max=24, step=1),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60, step=1),
        ParamSpec(name="stop_atr", label="初始止损 ATR 倍数", type="float", default=2.5, min=1.0, max=6.0, step=0.25),
        ParamSpec(name="trail_atr", label="吊灯追踪 ATR 倍数", type="float", default=5.5, min=1.5, max=10.0, step=0.25),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        lb = int(self.param("breakout_period"))
        self.hh = bt.indicators.Highest(self.data.high(-1), period=lb)
        self.ll = bt.indicators.Lowest(self.data.low(-1), period=lb)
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
        if atr_val <= 1e-12:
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

        # 1. Monotonic hard stop + Chandelier trail exit
        if pos_sign > 0 and self._stop_px is not None:
            if close_px <= self._stop_px or low_px <= self._stop_px:
                self.close_position(f"london_ny_long_stop @ {self._stop_px:.2f}")
                return
            self._peak = max(self._peak, high_px)
            self._stop_px = max(self._stop_px, self._peak - trail_m * atr_val)
        elif pos_sign < 0 and self._stop_px is not None:
            if close_px >= self._stop_px or high_px >= self._stop_px:
                self.close_position(f"london_ny_short_stop @ {self._stop_px:.2f}")
                return
            self._trough = min(self._trough, low_px)
            self._stop_px = min(self._stop_px, self._trough + trail_m * atr_val)

        # 2. Session liquidity window filter (UTC)
        bar_dt = self.data.datetime.datetime(0)
        hr = bar_dt.hour
        start_hr = int(self.param("start_hour_utc"))
        end_hr = int(self.param("end_hour_utc"))
        in_session = (start_hr <= hr <= end_hr) if start_hr <= end_hr else (hr >= start_hr or hr <= end_hr)
        if not in_session:
            return

        slope_n = int(self.param("slope_bars"))
        if len(self.macro) <= slope_n:
            return
        macro_now = float(self.macro[0])
        macro_prev = float(self.macro[-slope_n])
        lots = int(self.param("lots"))

        if close_px > float(self.hh[0]) and close_px > macro_now and macro_now > macro_prev:
            if pos_sign <= 0:
                self.open_long(size=lots)
                self.log(f"欧美时段多头突破 > {float(self.hh[0]):.2f}")
        elif close_px < float(self.ll[0]) and close_px < macro_now and macro_now < macro_prev:
            if pos_sign >= 0:
                self.open_short(size=lots)
                self.log(f"欧美时段空头突破 < {float(self.ll[0]):.2f}")
