"""ATR-band state changes for volatility-adjusted trend entries."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy


class SupertrendStateBreakStrategy(BaseGoldStrategy):
    strategy_id = "builtin_supertrend_state_break"
    strategy_name = "Supertrend ATR 状态突破"
    category = "趋势跟踪"
    description = (
        "以 ATR(14) 的三倍构建 Supertrend 波动边界，收盘突破前一根边界后切换方向；"
        "使用 ATR 风险预算定仓和吊灯追踪止损。"
    )
    default_timeframe = "1h"

    def on_init(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=14)
        self._upper: float | None = None
        self._lower: float | None = None
        self._state = 0
        self._peak = 0.0
        self._trough = 0.0
        self._stop_px = 0.0

    def on_bar(self) -> None:
        atr = float(self.atr[0])
        close = float(self.data.close[0])
        pos = self.get_position()
        if self.is_placeholder_bar() or atr <= 0:
            return

        prior_upper = self._upper
        prior_lower = self._lower
        midpoint = (float(self.data.high[0]) + float(self.data.low[0])) / 2.0
        basic_upper = midpoint + 3.0 * atr
        basic_lower = midpoint - 3.0 * atr
        self._upper = (
            min(basic_upper, prior_upper)
            if prior_upper is not None and close < prior_upper
            else basic_upper
        )
        self._lower = (
            max(basic_lower, prior_lower)
            if prior_lower is not None and close > prior_lower
            else basic_lower
        )

        previous_state = self._state
        if prior_upper is not None and close > prior_upper:
            self._state = 1
        elif prior_lower is not None and close < prior_lower:
            self._state = -1

        if pos > 0:
            self._peak = max(self._peak, float(self.data.high[0]))
            self._stop_px = max(self._stop_px, self._peak - 5.0 * atr)
            if close <= self._stop_px or self._state < 0:
                self.close_position("Supertrend state or ATR trail exit")
        elif pos < 0:
            self._trough = min(self._trough, float(self.data.low[0]))
            self._stop_px = min(self._stop_px, self._trough + 5.0 * atr)
            if close >= self._stop_px or self._state > 0:
                self.close_position("Supertrend state or ATR trail exit")
        elif self._state != previous_state:
            lots = self.atr_unit_size(atr, 0.25)
            if lots <= 0:
                return
            if self._state > 0:
                self._peak = float(self.data.high[0])
                self._stop_px = close - 2.5 * atr
                self.open_long(size=lots)
            elif self._state < 0:
                self._trough = float(self.data.low[0])
                self._stop_px = close + 2.5 * atr
                self.open_short(size=lots)
