"""Discrete-time Hawkes self-exciting cascade exhaustion reversal strategy."""

import math

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class HawkesCascadeIndicator(bt.Indicator):
    """Track directional self-exciting shock intensities and an adaptive quantile threshold."""

    lines = ("bull_intensity", "bear_intensity", "total_intensity", "threshold", "atr")
    params = (
        ("atr_period", 14),
        ("decay_half_life", 4.0),
        ("shock_atr", 1.2),
        ("quantile_lb", 96),
        ("quantile_pct", 0.85),
    )

    def __init__(self) -> None:
        self.atr_ind = bt.ind.ATR(self.data, period=int(self.p.atr_period))
        self.addminperiod(max(int(self.p.atr_period), 20))
        half_life = max(0.5, float(self.p.decay_half_life))
        self._decay = math.exp(-math.log(2.0) / half_life)
        self._bull_i = 0.0
        self._bear_i = 0.0
        self._hist: list[float] = []

    def next(self) -> None:
        atr_val = float(self.atr_ind[0])
        self.lines.atr[0] = atr_val
        if atr_val <= 1e-12:
            self.lines.bull_intensity[0] = self._bull_i
            self.lines.bear_intensity[0] = self._bear_i
            self.lines.total_intensity[0] = self._bull_i + self._bear_i
            self.lines.threshold[0] = 999.0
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

        up_impulse = max(0.0, max(net_move, body_move))
        dn_impulse = max(0.0, max(-net_move, -body_move))

        # Self-excitation kicks in nonlinearly once bar range/move clears the baseline shock threshold.
        up_shock = max(0.0, (up_impulse + 0.35 * max(0.0, bar_range - shock_thr)) - 0.6 * shock_thr)
        dn_shock = max(0.0, (dn_impulse + 0.35 * max(0.0, bar_range - shock_thr)) - 0.6 * shock_thr)

        self._bull_i = self._decay * self._bull_i + up_shock
        self._bear_i = self._decay * self._bear_i + dn_shock
        total_i = self._bull_i + self._bear_i

        self._hist.append(total_i)
        lb = max(20, int(self.p.quantile_lb))
        if len(self._hist) > lb:
            self._hist = self._hist[-lb:]

        sorted_vals = sorted(self._hist)
        q_idx = min(len(sorted_vals) - 1, max(0, int((len(sorted_vals) - 1) * float(self.p.quantile_pct))))
        # Require minimum nontrivial cascade level so quiet periods don't trigger false spikes.
        thr = max(1.2, sorted_vals[q_idx])

        self.lines.bull_intensity[0] = self._bull_i
        self.lines.bear_intensity[0] = self._bear_i
        self.lines.total_intensity[0] = total_i
        self.lines.threshold[0] = thr


class HawkesExhaustionStrategy(BaseGoldStrategy):
    strategy_id = "builtin_hawkes_exhaustion"
    strategy_name = "Hawkes 自激发冲量衰竭反转"
    category = "均值回归"
    description = (
        "用离散时间 Hawkes 自激发过程量化连续单边扫损脉冲强度；当单向冲击强度冲入高分位区间后"
        "出现长影线收回或实体衰减反转信号时，反向切入捕捉流动性回补波段，配结构硬止损、ATR 移动保护与时间止损。"
    )
    default_timeframe = "15m"
    param_specs = (
        ParamSpec(name="decay_half_life", label="Hawkes 衰减半衰期(根)", type="float", default=4.0, min=1.0, max=20.0, step=0.5),
        ParamSpec(name="shock_atr", label="脉冲激发门槛(ATR)", type="float", default=1.1, min=0.5, max=3.0, step=0.1),
        ParamSpec(name="quantile_lb", label="分位回看窗口", type="int", default=96, min=32, max=240, step=16),
        ParamSpec(name="quantile_pct", label="高潮强度分位(0-1)", type="float", default=0.85, min=0.65, max=0.98, step=0.05),
        ParamSpec(name="cluster_window", label="峰值后衰减观察窗", type="int", default=2, min=0, max=6, step=1),
        ParamSpec(name="wick_ratio", label="最小拒止影线占比", type="float", default=0.35, min=0.15, max=0.75, step=0.05),
        ParamSpec(name="swing_lb", label="流动性刺破回看根数", type="int", default=10, min=3, max=40, step=1),
        ParamSpec(name="ema_trend", label="宏观趋势 EMA(0=不限制)", type="int", default=0, min=0, max=240, step=20),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60),
        ParamSpec(name="stop_atr", label="结构硬止损 ATR", type="float", default=1.5, min=0.5, max=5.0, step=0.25),
        ParamSpec(name="tp_atr", label="均值目标止盈 ATR(0=禁用)", type="float", default=3.0, min=0.0, max=8.0, step=0.5),
        ParamSpec(name="be_atr", label="保本触发 ATR(0=禁用)", type="float", default=1.2, min=0.0, max=4.0, step=0.2),
        ParamSpec(name="trail_atr", label="吊灯追踪 ATR", type="float", default=2.5, min=0.8, max=8.0, step=0.25),
        ParamSpec(name="max_hold_bars", label="最大持仓根数(0=不限)", type="int", default=24, min=0, max=120, step=4),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50),
        ParamSpec(name="risk_pct", label="每 ATR 权益占比%(0=固定手数)", type="float", default=0.0, min=0.0, max=5.0, step=0.05),
    )

    def on_init(self) -> None:
        self.hawkes = HawkesCascadeIndicator(
            self.data,
            atr_period=int(self.param("atr_period")),
            decay_half_life=float(self.param("decay_half_life")),
            shock_atr=float(self.param("shock_atr")),
            quantile_lb=int(self.param("quantile_lb")),
            quantile_pct=float(self.param("quantile_pct")),
        )
        swing_lb = int(self.param("swing_lb"))
        self.swing_hi = bt.ind.Highest(self.data.high(-1), period=swing_lb)
        self.swing_lo = bt.ind.Lowest(self.data.low(-1), period=swing_lb)
        ema_p = int(self.param("ema_trend"))
        self.ema_filter = bt.ind.EMA(self.data.close, period=ema_p) if ema_p > 0 else None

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
        thr = float(self.hawkes.threshold[0])

        if bear_i >= thr and bear_i > bull_i:
            self._last_bear_spike_bar = self._bar_idx
        if bull_i >= thr and bull_i > bear_i:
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
        long_reject = (
            lower_wick >= wick_ratio * rng and close > open_px
        ) or (low < prev_lo and close > prev_lo and close > open_px)
        short_reject = (
            upper_wick >= wick_ratio * rng and close < open_px
        ) or (high > prev_hi and close < prev_hi and close < open_px)

        if self.ema_filter is not None:
            ema_val = float(self.ema_filter[0])
            allow_long = close >= ema_val
            allow_short = close <= ema_val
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
                self.log(f"Hawkes bear exhaustion long I-={bear_i:.2f}>={thr:.2f}")
        elif bull_recent and short_reject and allow_short:
            self._sl_px = high + sl_m * atr_val
            self._tp_px = close - tp_m * atr_val if tp_m > 0 else 0.0
            if self.open_short(size=lots) is not None:
                self._entry_px = close
                self._trough = low
                self._bars_held = 0
                self._last_bull_spike_bar = -999
                self.log(f"Hawkes bull exhaustion short I+={bull_i:.2f}>={thr:.2f}")
