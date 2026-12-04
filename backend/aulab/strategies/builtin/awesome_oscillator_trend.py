"""Follow zero-line changes in the Awesome Oscillator with ATR risk controls."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy


class AwesomeOscillatorTrendStrategy(BaseGoldStrategy):
    strategy_id = "builtin_awesome_oscillator_trend"
    strategy_name = "AO 零轴动量 + ATR 风险管理"
    category = "趋势跟踪"
    description = (
        "Awesome Oscillator(5,34) 零轴上穿/下穿触发方向信号，并由 EMA(150) 过滤宏观方向；"
        "使用 2.5 倍 ATR 初始保护、4.5 倍 ATR 吊灯追踪及 0.25% ATR 风险预算。"
    )
    default_timeframe = "1h"

    def on_init(self) -> None:
        median = (self.data.high + self.data.low) / 2
        self.ao = bt.ind.SMA(median, period=5) - bt.ind.SMA(median, period=34)
        self.ema = bt.ind.EMA(self.data.close, period=150)
        self.atr = bt.ind.ATR(self.data, period=14)
        self._peak = 0.0
        self._trough = 0.0
        self._stop_px = 0.0

    def on_bar(self) -> None:
        close = float(self.data.close[0])
        atr = float(self.atr[0])
        pos = self.get_position()
        ao = float(self.ao[0])
        previous_ao = float(self.ao[-1])
        if self.is_placeholder_bar() or atr <= 0:
            return

        if pos > 0:
            self._peak = max(self._peak, float(self.data.high[0]))
            self._stop_px = max(self._stop_px, self._peak - 4.5 * atr)
            if close <= self._stop_px or (previous_ao >= 0 and ao < 0):
                self.close_position("AO momentum or ATR trail exit")
        elif pos < 0:
            self._trough = min(self._trough, float(self.data.low[0]))
            self._stop_px = min(self._stop_px, self._trough + 4.5 * atr)
            if close >= self._stop_px or (previous_ao <= 0 and ao > 0):
                self.close_position("AO momentum or ATR trail exit")
        elif previous_ao <= 0 < ao and close > float(self.ema[0]):
            lots = self.atr_unit_size(atr, 0.25)
            if lots > 0:
                self._peak = float(self.data.high[0])
                self._stop_px = close - 2.5 * atr
                self.open_long(size=lots)
        elif previous_ao >= 0 > ao and close < float(self.ema[0]):
            lots = self.atr_unit_size(atr, 0.25)
            if lots > 0:
                self._trough = float(self.data.low[0])
                self._stop_px = close + 2.5 * atr
                self.open_short(size=lots)
