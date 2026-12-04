import backtrader as bt

from aulab.sdk import BaseGoldStrategy


class CoppockSymmetricGold(BaseGoldStrategy):
    strategy_id = "builtin_coppock_symmetric_trend"
    strategy_name = "Coppock ROC 对称趋势"
    category = "趋势跟踪"
    description = "以 14/11 期 ROC 加权曲线零轴穿越识别多空趋势，并由 EMA(150) 过滤方向。"
    default_timeframe = "1h"

    def on_init(self) -> None:
        self.curve = bt.ind.WMA(
            bt.ind.ROC(self.data.close, period=14) + bt.ind.ROC(self.data.close, period=11),
            period=10,
        )
        self.ema = bt.ind.EMA(self.data.close, period=150)
        self.atr = bt.ind.ATR(self.data, period=14)
        self.peak = self.trough = 0.0
        self.stop_px = 0.0

    def on_bar(self) -> None:
        close = float(self.data.close[0])
        atr = float(self.atr[0])
        value, prior = float(self.curve[0]), float(self.curve[-1])
        pos = self.get_position()
        if self.is_placeholder_bar() or atr <= 0:
            return
        if pos > 0:
            self.peak = max(self.peak, float(self.data.high[0]))
            self.stop_px = max(self.stop_px, self.peak - 5.0 * atr)
            if close <= self.stop_px or (prior >= 0 > value):
                self.close_position("Coppock reversal or ATR trail")
        elif pos < 0:
            self.trough = min(self.trough, float(self.data.low[0]))
            self.stop_px = min(self.stop_px, self.trough + 5.0 * atr)
            if close >= self.stop_px or (prior <= 0 < value):
                self.close_position("Coppock reversal or ATR trail")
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
