import backtrader as bt
import numpy as np

from aulab.sdk import BaseGoldStrategy


class RegressionTrendGold(BaseGoldStrategy):
    strategy_id = "builtin_regression_trend_quality"
    strategy_name = "线性回归趋势质量"
    category = "趋势跟踪"
    description = "仅在 30 根收盘价线性回归拟合度与归一化斜率同时达标时顺势交易。"
    default_timeframe = "1h"

    def on_init(self) -> None:
        self.ema = bt.ind.EMA(self.data.close, period=150)
        self.atr = bt.ind.ATR(self.data, period=14)
        self.x = np.arange(30, dtype=float)
        self.peak = self.trough = 0.0
        self.stop_px = 0.0

    def on_bar(self) -> None:
        prices = np.asarray(self.data.close.get(size=30), dtype=float)
        if len(prices) < 30:
            return
        atr = float(self.atr[0])
        close = float(self.data.close[0])
        slope = float(np.polyfit(self.x, prices, 1)[0])
        quality = float(np.corrcoef(self.x, prices)[0, 1] ** 2)
        pos = self.get_position()
        if self.is_placeholder_bar() or atr <= 0 or not np.isfinite(quality):
            return
        if pos > 0:
            self.peak = max(self.peak, float(self.data.high[0]))
            self.stop_px = max(self.stop_px, self.peak - 4.5 * atr)
            if close <= self.stop_px or slope <= 0:
                self.close_position("Regression slope reversal or ATR trail")
        elif pos < 0:
            self.trough = min(self.trough, float(self.data.low[0]))
            self.stop_px = min(self.stop_px, self.trough + 4.5 * atr)
            if close >= self.stop_px or slope >= 0:
                self.close_position("Regression slope reversal or ATR trail")
        elif quality >= 0.3 and slope > 0.01 * atr and close > float(self.ema[0]):
            lots = self.atr_unit_size(atr, 0.25)
            if lots > 0:
                self.peak = float(self.data.high[0])
                self.stop_px = close - 2.5 * atr
                self.open_long(size=lots)
        elif quality >= 0.3 and slope < -0.01 * atr and close < float(self.ema[0]):
            lots = self.atr_unit_size(atr, 0.25)
            if lots > 0:
                self.trough = float(self.data.low[0])
                self.stop_px = close + 2.5 * atr
                self.open_short(size=lots)
