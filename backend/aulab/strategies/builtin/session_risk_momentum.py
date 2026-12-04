"""London and New York session breakout with volatility-budgeted sizing."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class SessionRiskMomentumStrategy(BaseGoldStrategy):
    strategy_id = "builtin_session_risk_momentum"
    strategy_name = "欧美时段突破 + ATR 风险预算"
    category = "日内突破"
    description = (
        "只在伦敦至纽约主力流动时段交易前 N 根高低点突破，配合 EMA 斜率方向过滤、"
        "ATR 硬止损与吊灯追踪，并按 ATR 风险预算动态计算手数。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="start_hour_utc", label="窗口开始小时(UTC)", type="int", default=7, min=0, max=23),
        ParamSpec(name="end_hour_utc", label="窗口结束小时(UTC)", type="int", default=16, min=0, max=23),
        ParamSpec(name="breakout_period", label="突破回看根数", type="int", default=12, min=4, max=72, step=2),
        ParamSpec(name="macro_ema", label="宏观趋势 EMA", type="int", default=120, min=40, max=300, step=10),
        ParamSpec(name="slope_bars", label="EMA 斜率回看根数", type="int", default=6, min=1, max=24),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60),
        ParamSpec(name="stop_atr", label="初始止损 ATR 倍数", type="float", default=2.5, min=1.0, max=6.0, step=0.25),
        ParamSpec(name="trail_atr", label="吊灯追踪 ATR 倍数", type="float", default=5.5, min=1.5, max=10.0, step=0.25),
        ParamSpec(name="risk_pct", label="每 ATR 权益风险(%)", type="float", default=0.25, min=0.05, max=1.0, step=0.05),
    )

    def on_init(self) -> None:
        lookback = int(self.param("breakout_period"))
        self.high = bt.ind.Highest(self.data.high(-1), period=lookback)
        self.low = bt.ind.Lowest(self.data.low(-1), period=lookback)
        self.macro = bt.ind.EMA(self.data.close, period=int(self.param("macro_ema")))
        self.atr = bt.ind.ATR(self.data, period=int(self.param("atr_period")))
        self._last_pos_sign = 0
        self._peak = 0.0
        self._trough = 0.0
        self._stop_px: float | None = None

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        atr = float(self.atr[0])
        if atr <= 1e-12:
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
                self._stop_px = float(self.position.price) - float(self.param("stop_atr")) * atr
            elif side < 0:
                self._trough = min(float(self.position.price), low)
                self._stop_px = float(self.position.price) + float(self.param("stop_atr")) * atr
            else:
                self._stop_px = None

        if side > 0 and self._stop_px is not None:
            if close <= self._stop_px or low <= self._stop_px:
                self.close_position("session breakout long stop")
                return
            self._peak = max(self._peak, high)
            self._stop_px = max(self._stop_px, self._peak - float(self.param("trail_atr")) * atr)
        elif side < 0 and self._stop_px is not None:
            if close >= self._stop_px or high >= self._stop_px:
                self.close_position("session breakout short stop")
                return
            self._trough = min(self._trough, low)
            self._stop_px = min(self._stop_px, self._trough + float(self.param("trail_atr")) * atr)

        bar_hour = self.bar_datetime().hour
        start = int(self.param("start_hour_utc"))
        end = int(self.param("end_hour_utc"))
        in_window = (start <= bar_hour <= end) if start <= end else (bar_hour >= start or bar_hour <= end)
        if not in_window:
            return
        slope_bars = int(self.param("slope_bars"))
        if len(self.macro) <= slope_bars:
            return
        macro = float(self.macro[0])
        macro_prev = float(self.macro[-slope_bars])
        lots = self.atr_unit_size(atr, float(self.param("risk_pct")))
        if close > float(self.high[0]) and close > macro and macro > macro_prev and side <= 0:
            self.open_long(size=lots)
        elif close < float(self.low[0]) and close < macro and macro < macro_prev and side >= 0:
            self.open_short(size=lots)
