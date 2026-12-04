import backtrader as bt

from aulab.sdk import BaseGoldStrategy


class DpoSwingGold(BaseGoldStrategy):
    strategy_id = "builtin_dpo_macro_swing"
    strategy_name = "DPO 去趋势摆动 + 宏观过滤"
    category = "趋势跟踪"
    description = "DPO 零轴穿越触发方向信号，EMA(150) 过滤宏观方向，EMA 反转或 5 倍 ATR 吊灯出场。"
    default_timeframe = "1h"

    def on_init(self) -> None:
        sma = bt.ind.SMA(self.data.close, period=20)
        self.dpo = self.data.close - sma(-11)
        self.ema = bt.ind.EMA(self.data.close, period=150)
        self.atr = bt.ind.ATR(self.data, period=14)
        self.peak = self.trough = 0.0
        self.stop_px = 0.0

    def on_bar(self) -> None:
        close = float(self.data.close[0])
        atr = float(self.atr[0])
        value, prior = float(self.dpo[0]), float(self.dpo[-1])
        pos = self.get_position()
        if self.is_placeholder_bar() or atr <= 0:
            return
        if pos > 0:
            self.peak = max(self.peak, float(self.data.high[0]))
            self.stop_px = max(self.stop_px, self.peak - 5.0 * atr)
            if close <= self.stop_px or close < float(self.ema[0]):
                self.close_position("DPO reversal or ATR trail")
        elif pos < 0:
            self.trough = min(self.trough, float(self.data.low[0]))
            self.stop_px = min(self.stop_px, self.trough + 5.0 * atr)
            if close >= self.stop_px or close > float(self.ema[0]):
                self.close_position("DPO reversal or ATR trail")
        elif prior <= 0 < value and close > float(self.ema[0]):
            lots = self.atr_unit_size(atr, 0.25)
            if lots > 0:
                self.peak = float(self.data.high[0])
                self.stop_px = close - 2.5 * atr
                self.open_long(size=lots)
        elif prior >= 0 > value and close < float(self.ema[0]):
            lots = self.atr_unit_size(atr, 0.25)
            if lots > 0:
                self.trough = float(self.data.low[0])
                self.stop_px = close + 2.5 * atr
                self.open_short(size=lots)
