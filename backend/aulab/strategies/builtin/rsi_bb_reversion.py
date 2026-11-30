"""High-win-rate RSI + Bollinger Bands mean reversion with trend guard and ATR stops."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class RsiBollingerReversionStrategy(BaseGoldStrategy):
    strategy_id = "builtin_rsi_bb_reversion"
    strategy_name = "高胜率 RSI + 布林带回归"
    category = "均值回归"
    description = (
        "结合布林带极值与 RSI 超买/超卖共振入场（可选均线顺势滤波防止逆大单边），"
        "价格回归中轨或达到 ATR 止盈目标立即落袋，严格配合 ATR 硬止损。"
    )
    default_timeframe = "15m"
    param_specs = (
        ParamSpec(name="bb_period", label="布林周期", type="int", default=20, min=10, max=60, step=1),
        ParamSpec(name="bb_dev", label="布林标准差倍数", type="float", default=1.5, min=1.0, max=3.5, step=0.1),
        ParamSpec(name="rsi_period", label="RSI 周期", type="int", default=14, min=5, max=30, step=1),
        ParamSpec(name="rsi_oversold", label="RSI 超卖阈值", type="int", default=40, min=15, max=48, step=2),
        ParamSpec(name="rsi_overbought", label="RSI 超买阈值", type="int", default=60, min=52, max=85, step=2),
        ParamSpec(name="trend_ema_period", label="顺势过滤 EMA(0关闭)", type="int", default=120, min=0, max=300, step=20),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=40, step=1),
        ParamSpec(name="tp_atr_mult", label="ATR 止盈倍数(0仅用中轨)", type="float", default=1.2, min=0.0, max=5.0, step=0.2),
        ParamSpec(name="stop_atr_mult", label="ATR 止损倍数", type="float", default=2.0, min=0.5, max=6.0, step=0.2),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        self.boll = bt.indicators.BollingerBands(
            self.data.close,
            period=int(self.param("bb_period")),
            devfactor=float(self.param("bb_dev")),
        )
        self.rsi = bt.indicators.RSI(self.data.close, period=int(self.param("rsi_period")))
        self.atr = bt.indicators.ATR(self.data, period=int(self.param("atr_period")))
        ema_p = int(self.param("trend_ema_period"))
        self.trend_ema = bt.indicators.EMA(self.data.close, period=ema_p) if ema_p > 0 else None

    def on_bar(self) -> None:
        if not self.in_session():
            return
        if self._instrument in ("AU", "GC") and float(self.data.volume[0]) <= 0:
            return

        pos = self.get_position()
        close_px = float(self.data.close[0])
        atr_val = float(self.atr[0])
        mid_px = float(self.boll.lines.mid[0])
        top_px = float(self.boll.lines.top[0])
        bot_px = float(self.boll.lines.bot[0])
        rsi_val = float(self.rsi[0])
        tp_mult = float(self.param("tp_atr_mult"))
        stop_mult = float(self.param("stop_atr_mult"))

        if pos > 0:
            entry_px = float(self.position.price)
            tp_hit = close_px >= mid_px or (tp_mult > 0 and close_px >= entry_px + atr_val * tp_mult)
            sl_hit = close_px <= entry_px - atr_val * stop_mult
            if sl_hit:
                self.close_position(f"long_stop @ {close_px:.2f}")
            elif tp_hit:
                self.close_position(f"long_tp @ {close_px:.2f}")
            return

        if pos < 0:
            entry_px = float(self.position.price)
            tp_hit = close_px <= mid_px or (tp_mult > 0 and close_px <= entry_px - atr_val * tp_mult)
            sl_hit = close_px >= entry_px + atr_val * stop_mult
            if sl_hit:
                self.close_position(f"short_stop @ {close_px:.2f}")
            elif tp_hit:
                self.close_position(f"short_tp @ {close_px:.2f}")
            return

        lots = int(self.param("lots"))
        allow_long = self.trend_ema is None or close_px >= float(self.trend_ema[0])
        allow_short = self.trend_ema is None or close_px <= float(self.trend_ema[0])

        if allow_long and close_px <= bot_px and rsi_val <= float(self.param("rsi_oversold")):
            self.open_long(size=lots)
        elif allow_short and close_px >= top_px and rsi_val >= float(self.param("rsi_overbought")):
            self.open_short(size=lots)
