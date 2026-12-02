"""Discrete-time Hawkes self-exciting cascade pullback/exhaustion strategy."""

import math

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class HawkesCascadeIndicator(bt.Indicator):
    """Track directional self-exciting shock intensities via exponential decay."""

    lines = ("bull_intensity", "bear_intensity", "atr")
    params = (
        ("atr_period", 14),
        ("decay_half_life", 4.0),
        ("shock_atr", 0.7),
    )

    def __init__(self) -> None:
        self.atr_ind = bt.ind.ATR(self.data, period=int(self.p.atr_period))
        self.addminperiod(max(int(self.p.atr_period), 16))
        half_life = max(0.5, float(self.p.decay_half_life))
        self._decay = math.exp(-math.log(2.0) / half_life)
        self._bull_i = 0.0
        self._bear_i = 0.0

    def next(self) -> None:
        atr_val = float(self.atr_ind[0])
        self.lines.atr[0] = atr_val
        if atr_val <= 1e-12:
            self.lines.bull_intensity[0] = self._bull_i
            self.lines.bear_intensity[0] = self._bear_i
            return

        o = float(self.data.open[0])
        h = float(self.data.high[0])
        l_px = float(self.data.low[0])
        c = float(self.data.close[0])
        prev_c = float(self.data.close[-1])

        bar_range = max(0.0, h - l_px) / atr_val
        net_move = (c - prev_c) / atr_val
        body_move = (c - o) / atr_val
        shock_thr = float(self.p.shock_atr)

        up_impulse = max(0.0, net_move, body_move)
        dn_impulse = max(0.0, -net_move, -body_move)

        up_shock = max(0.0, up_impulse + 0.30 * max(0.0, bar_range - shock_thr) - 0.50 * shock_thr)
        dn_shock = max(0.0, dn_impulse + 0.30 * max(0.0, bar_range - shock_thr) - 0.50 * shock_thr)

        self._bull_i = self._decay * self._bull_i + up_shock
        self._bear_i = self._decay * self._bear_i + dn_shock

        self.lines.bull_intensity[0] = self._bull_i
        self.lines.bear_intensity[0] = self._bear_i


class HawkesExhaustionStrategy(BaseGoldStrategy):
    strategy_id = "builtin_hawkes_exhaustion"
    strategy_name = "Hawkes 自激发冲量扫损回踩"
    category = "趋势跟踪"
    description = (
        "用离散时间 Hawkes 自激发过程量化短时急跌/急涨踩踏强度；在 EMA 快慢线大势方向一致时，"
        "捕捉逆势自激发冲击突破门槛并刺破前 N 根高低点后的阳/阴线收回买点，用结构止损与 ATR 吊灯长拿波段。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="ema_fast", label="顺势快线 EMA", type="int", default=15, min=5, max=120),
        ParamSpec(name="ema_slow", label="顺势慢线 EMA(0=不限制)", type="int", default=50, min=0, max=240),
        ParamSpec(name="decay_half_life", label="Hawkes 衰减半衰期(根)", type="float", default=4.0, min=1.0, max=20.0, step=0.5),
        ParamSpec(name="shock_atr", label="单根激发门槛(ATR)", type="float", default=0.7, min=0.3, max=2.5, step=0.1),
        ParamSpec(name="intensity_thr", label="自激发累计强度门槛", type="float", default=1.1, min=0.2, max=3.0, step=0.1),
        ParamSpec(name="cluster_window", label="峰值后观察窗(根)", type="int", default=4, min=0, max=10, step=1),
        ParamSpec(name="swing_lb", label="流动性刺破回看根数", type="int", default=15, min=3, max=50, step=1),
        ParamSpec(name="wick_ratio", label="最小影线占比(0=仅需收回)", type="float", default=0.0, min=0.0, max=0.7, step=0.05),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60),
        ParamSpec(name="stop_atr", label="结构硬止损 ATR", type="float", default=2.0, min=0.5, max=5.0, step=0.25),
        ParamSpec(name="be_atr", label="保本触发 ATR(0=禁用)", type="float", default=0.0, min=0.0, max=4.0, step=0.25),
        ParamSpec(name="trail_atr", label="吊灯追踪 ATR", type="float", default=5.5, min=1.0, max=10.0, step=0.25),
        ParamSpec(name="tp_atr", label="固定止盈 ATR(0=禁用)", type="float", default=0.0, min=0.0, max=10.0, step=0.5),
        ParamSpec(name="max_hold_bars", label="最大持仓根数(0=不限)", type="int", default=0, min=0, max=200, step=12),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50),
        ParamSpec(name="risk_pct", label="每 ATR 权益占比%(0=固定手数)", type="float", default=0.0, min=0.0, max=5.0, step=0.05),
    )

    def on_init(self) -> None:
        self.hawkes = HawkesCascadeIndicator(
            self.data,
            atr_period=int(self.param("atr_period")),
            decay_half_life=float(self.param("decay_half_life")),
            shock_atr=float(self.param("shock_atr")),
        )
        swing_lb = int(self.param("swing_lb"))
        self.swing_hi = bt.ind.Highest(self.data.high(-1), period=swing_lb)
        self.swing_lo = bt.ind.Lowest(self.data.low(-1), period=swing_lb)

        es_p = int(self.param("ema_slow"))
        ef_p = int(self.param("ema_fast"))
        self.ema_fast = bt.ind.EMA(self.data.close, period=ef_p) if es_p > 0 else None
        self.ema_slow = bt.ind.EMA(self.data.close, period=es_p) if es_p > 0 else None

        self._bar_idx = 0
        self._last_bear_spike_bar = -999
        self._last_bull_spike_bar = -999
        self._entry_px = 0.0
        self._sl_px = 0.0
        self._tp_px = 0.0
        self._peak = 0.0
        self._trough = 0.0
        self._bars_held = 0
        self._last_pos_sign = 0

    def _manage_exit(self, pos_sign: int, high: float, low: float, close: float, atr_val: float) -> bool:
        if pos_sign == 0:
            return False
        self._bars_held += 1
        trail_m = float(self.param("trail_atr"))
        be_m = float(self.param("be_atr"))
        tp_m = float(self.param("tp_atr"))
        max_hold = int(self.param("max_hold_bars"))

        if pos_sign > 0:
            self._peak = max(self._peak, high)
            stop = max(self._sl_px, self._peak - atr_val * trail_m)
            if be_m > 0 and (self._peak - self._entry_px) >= atr_val * be_m:
                stop = max(stop, self._entry_px)
            if close <= stop:
                self.close_position(f"hawkes_long_sl @ {stop:.2f}")
                return True
            if tp_m > 0 and self._tp_px > 0 and close >= self._tp_px:
                self.close_position(f"hawkes_long_tp @ {self._tp_px:.2f}")
                return True
        else:
            self._trough = min(self._trough, low)
            stop = min(self._sl_px, self._trough + atr_val * trail_m)
            if be_m > 0 and (self._entry_px - self._trough) >= atr_val * be_m:
                stop = min(stop, self._entry_px)
            if close >= stop:
                self.close_position(f"hawkes_short_sl @ {stop:.2f}")
                return True
            if tp_m > 0 and self._tp_px > 0 and close <= self._tp_px:
                self.close_position(f"hawkes_short_tp @ {self._tp_px:.2f}")
                return True

        if max_hold > 0 and self._bars_held >= max_hold:
            self.close_position(f"hawkes_time_exit ({self._bars_held} bars)")
            return True
        return False

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        self._bar_idx += 1
        atr_val = float(self.hawkes.atr[0])
        if atr_val <= 1e-12 or len(self.data) < 3:
            return

        open_px = float(self.data.open[0])
        high = float(self.data.high[0])
        low = float(self.data.low[0])
        close = float(self.data.close[0])

        pos = self.get_position()
        pos_sign = 1 if pos > 0 else (-1 if pos < 0 else 0)
        if pos_sign != 0 and self._last_pos_sign == 0:
            self._entry_px = close
            self._peak = high
            self._trough = low
            self._bars_held = 0
        elif pos_sign == 0:
            self._bars_held = 0
        self._last_pos_sign = pos_sign

        if self._manage_exit(pos_sign, high, low, close, atr_val):
            return

        bull_i = float(self.hawkes.bull_intensity[0])
        bear_i = float(self.hawkes.bear_intensity[0])
        thr = float(self.param("intensity_thr"))

        if bear_i >= thr:
            self._last_bear_spike_bar = self._bar_idx
        if bull_i >= thr:
            self._last_bull_spike_bar = self._bar_idx

        if pos_sign != 0:
            return

        rng = max(1e-9, high - low)
        lower_wick = min(open_px, close) - low
        upper_wick = high - max(open_px, close)
        wick_ratio = float(self.param("wick_ratio"))
        cluster_win = int(self.param("cluster_window"))

        bear_recent = 0 <= (self._bar_idx - self._last_bear_spike_bar) <= cluster_win
        bull_recent = 0 <= (self._bar_idx - self._last_bull_spike_bar) <= cluster_win

        prev_lo = float(self.swing_lo[0])
        prev_hi = float(self.swing_hi[0])
        long_reject = low < prev_lo and close > open_px and (wick_ratio <= 0 or lower_wick >= wick_ratio * rng)
        short_reject = high > prev_hi and close < open_px and (wick_ratio <= 0 or upper_wick >= wick_ratio * rng)

        if self.ema_fast is not None and self.ema_slow is not None:
            ef = float(self.ema_fast[0])
            es = float(self.ema_slow[0])
            allow_long = ef > es and close > es
            allow_short = ef < es and close < es
        else:
            allow_long = True
            allow_short = True

        risk_pct = float(self.param("risk_pct"))
        lots = self.atr_unit_size(atr_val, risk_pct) if risk_pct > 0 else int(self.param("lots"))
        sl_m = float(self.param("stop_atr"))
        tp_m = float(self.param("tp_atr"))

        if bear_recent and long_reject and allow_long:
            self._sl_px = low - sl_m * atr_val
            self._tp_px = close + tp_m * atr_val if tp_m > 0 else 0.0
            if self.open_long(size=lots) is not None:
                self._entry_px = close
                self._peak = high
                self._bars_held = 0
                self._last_bear_spike_bar = -999
                self.log(f"Hawkes bear sweep long I-={bear_i:.2f}>={thr:.2f}")
        elif bull_recent and short_reject and allow_short:
            self._sl_px = high + sl_m * atr_val
            self._tp_px = close - tp_m * atr_val if tp_m > 0 else 0.0
            if self.open_short(size=lots) is not None:
                self._entry_px = close
                self._trough = low
                self._bars_held = 0
                self._last_bull_spike_bar = -999
                self.log(f"Hawkes bull sweep short I+={bull_i:.2f}>={thr:.2f}")
