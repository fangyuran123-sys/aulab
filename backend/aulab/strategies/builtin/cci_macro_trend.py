"""CCI momentum breakouts aligned with the macro trend."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy


class CciMacroTrendStrategy(BaseGoldStrategy):
    strategy_id = "builtin_cci_macro_trend"
    strategy_name = "CCI 宏观方向动量"
    category = "趋势跟踪"
    description = (
        "CCI(20) 上穿 +100 或下穿 -100 时确认商品动量，并要求价格位于 EMA(150) 同侧；"
        "CCI 回穿零轴或 ATR 吊灯止损时退出，按 ATR 风险预算定仓。"
    )
    default_timeframe = "1h"

    def on_init(self) -> None:
        self.cci = bt.ind.CCI(self.data, period=20)
        self.ema = bt.ind.EMA(self.data.close, period=150)
        self.atr = bt.ind.ATR(self.data, period=14)
        self._peak = 0.0
        self._trough = 0.0
        self._stop_px = 0.0

    def on_bar(self) -> None:
        close = float(self.data.close[0])
        atr = float(self.atr[0])
        pos = self.get_position()
        if self.is_placeholder_bar() or atr <= 0:
            return

        cci = float(self.cci[0])
        previous_cci = float(self.cci[-1])
        if pos > 0:
            self._peak = max(self._peak, float(self.data.high[0]))
            self._stop_px = max(self._stop_px, self._peak - 5.0 * atr)
            if close <= self._stop_px or (previous_cci >= 0 and cci < 0):
                self.close_position("CCI momentum or ATR trail exit")
        elif pos < 0:
            self._trough = min(self._trough, float(self.data.low[0]))
            self._stop_px = min(self._stop_px, self._trough + 5.0 * atr)
            if close >= self._stop_px or (previous_cci <= 0 and cci > 0):
                self.close_position("CCI momentum or ATR trail exit")
        elif previous_cci < 100 <= cci and close > float(self.ema[0]):
            lots = self.atr_unit_size(atr, 0.25)
            if lots > 0:
                self._peak = float(self.data.high[0])
                self._stop_px = close - 2.5 * atr
                self.open_long(size=lots)
        elif previous_cci > -100 >= cci and close < float(self.ema[0]):
            lots = self.atr_unit_size(atr, 0.25)
            if lots > 0:
                self._trough = float(self.data.low[0])
                self._stop_px = close + 2.5 * atr
                self.open_short(size=lots)
