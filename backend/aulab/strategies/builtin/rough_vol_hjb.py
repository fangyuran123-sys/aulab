"""Rough-Volatility clustering regime + HJB inventory/time-decay exit strategy."""

import math

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class RoughVolRegimeIndicator(bt.Indicator):
    """Multi-scale realized volatility ratio proxy for clustering & power-law decay."""

    lines = ("rv_fast", "rv_slow", "vol_ratio", "atr", "ema")
    params = (
        ("rv_fast_p", 6),
        ("rv_slow_p", 48),
        ("atr_period", 14),
        ("ema_period", 60),
    )

    def __init__(self) -> None:
        self.atr_ind = bt.ind.ATR(self.data, period=int(self.p.atr_period))
        self.ema_ind = bt.ind.EMA(self.data.close, period=int(self.p.ema_period))
        self.addminperiod(max(int(self.p.rv_slow_p) + 2, int(self.p.ema_period), int(self.p.atr_period)))
        self._rets: list[float] = []

    def next(self) -> None:
        c = float(self.data.close[0])
        prev_c = float(self.data.close[-1])
        ret = math.log(max(c, 1e-9) / max(prev_c, 1e-9))
        self._rets.append(ret)

        slow_p = max(12, int(self.p.rv_slow_p))
        fast_p = max(3, min(slow_p // 2, int(self.p.rv_fast_p)))
        if len(self._rets) > slow_p:
            self._rets = self._rets[-slow_p:]

        fast_slice = self._rets[-fast_p:]
        slow_slice = self._rets

        rv_f = math.sqrt(sum(r * r for r in fast_slice) / len(fast_slice))
        rv_s = math.sqrt(sum(r * r for r in slow_slice) / len(slow_slice))
        ratio = rv_f / max(rv_s, 1e-9)

        self.lines.rv_fast[0] = rv_f
        self.lines.rv_slow[0] = rv_s
        self.lines.vol_ratio[0] = ratio
        self.lines.atr[0] = float(self.atr_ind[0])
        self.lines.ema[0] = float(self.ema_ind[0])


class RoughVolHjbStrategy(BaseGoldStrategy):
    strategy_id = "builtin_rough_vol_hjb"
    strategy_name = "粗糙波动率聚集 + HJB 时间衰减出场"
    category = "趋势跟踪"
    description = (
        "利用多尺度已实现波动率比值捕捉波动率幂律聚集爆发（追随趋势突破）与脉冲见顶衰减（均值过冲回归），"
        "并用借鉴 HJB 库存控制理论的时间+方差双衰减吊灯出场（持仓越久/方差越大自动收紧止损并剔除僵持单）。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="rv_fast", label="短窗已实现波动率", type="int", default=6, min=3, max=24, step=1),
        ParamSpec(name="rv_slow", label="基准波动率长窗", type="int", default=48, min=20, max=168, step=8),
        ParamSpec(name="ema_period", label="趋势基准 EMA", type="int", default=60, min=20, max=200, step=10),
        ParamSpec(name="dc_lb", label="趋势突破通道周期", type="int", default=20, min=5, max=60, step=5),
        ParamSpec(name="breakout_vol_ratio", label="聚类突破波动比阈值", type="float", default=1.2, min=0.8, max=2.5, step=0.1),
        ParamSpec(name="enable_decay_mr", label="开启脉冲衰减回归腿(0/1)", type="int", default=0, min=0, max=1, step=1),
        ParamSpec(name="spike_vol_ratio", label="脉冲衰减峰值波动比", type="float", default=1.6, min=1.1, max=3.0, step=0.1),
        ParamSpec(name="mr_atr_dist", label="衰减回归偏离 ATR", type="float", default=2.2, min=1.0, max=5.0, step=0.2),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60),
        ParamSpec(name="init_stop_atr", label="初始硬止损 ATR", type="float", default=2.2, min=0.8, max=6.0, step=0.2),
        ParamSpec(name="init_trail_atr", label="初始吊灯 ATR", type="float", default=5.0, min=1.5, max=9.0, step=0.25),
        ParamSpec(name="min_trail_atr", label="HJB 最小收紧 ATR", type="float", default=1.8, min=0.5, max=4.0, step=0.2),
        ParamSpec(name="time_decay_rate", label="HJB 每根时间收紧系数", type="float", default=0.02, min=0.0, max=0.3, step=0.01),
        ParamSpec(name="vol_penalty", label="HJB 高波动惩罚系数", type="float", default=0.3, min=0.0, max=2.0, step=0.1),
        ParamSpec(name="be_atr", label="保本触发 ATR(0=禁用)", type="float", default=1.5, min=0.0, max=4.0, step=0.25),
        ParamSpec(name="max_hold_bars", label="HJB 最大僵持持有根数", type="int", default=96, min=0, max=240, step=12),
        ParamSpec(name="min_progress_atr", label="超时考核最低盈利 ATR", type="float", default=0.5, min=0.0, max=3.0, step=0.25),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50),
        ParamSpec(name="risk_pct", label="每 ATR 权益占比%(0=固定手数)", type="float", default=0.0, min=0.0, max=5.0, step=0.05),
    )

    def on_init(self) -> None:
        self.rv = RoughVolRegimeIndicator(
            self.data,
            rv_fast_p=int(self.param("rv_fast")),
            rv_slow_p=int(self.param("rv_slow")),
            atr_period=int(self.param("atr_period")),
            ema_period=int(self.param("ema_period")),
        )
        dc_lb = int(self.param("dc_lb"))
        self.dc_hi = bt.ind.Highest(self.data.high(-1), period=dc_lb)
        self.dc_lo = bt.ind.Lowest(self.data.low(-1), period=dc_lb)

        self._bar_idx = 0
        self._last_spike_bar = -999
        self._entry_px = 0.0
        self._sl_px = 0.0
        self._peak = 0.0
        self._trough = 0.0
        self._bars_held = 0
        self._last_pos_sign = 0

    def _manage_hjb_exit(
        self,
        pos_sign: int,
        high: float,
        low: float,
        close: float,
        atr_val: float,
        vol_ratio: float,
    ) -> bool:
        if pos_sign == 0:
            return False
        self._bars_held += 1

        init_trail = float(self.param("init_trail_atr"))
        min_trail = float(self.param("min_trail_atr"))
        decay_r = float(self.param("time_decay_rate"))
        vol_pen = float(self.param("vol_penalty"))
        be_m = float(self.param("be_atr"))
        max_hold = int(self.param("max_hold_bars"))
        min_prog = float(self.param("min_progress_atr"))

        # HJB-inspired inventory penalty: holding duration & excess variance tighten the exit anchor.
        eff_trail = max(
            min_trail,
            init_trail - decay_r * max(0, self._bars_held - 2) - vol_pen * max(0.0, vol_ratio - 1.0),
        )

        if pos_sign > 0:
            self._peak = max(self._peak, high)
            stop = max(self._sl_px, self._peak - atr_val * eff_trail)
            if be_m > 0 and (self._peak - self._entry_px) >= atr_val * be_m:
                stop = max(stop, self._entry_px)
            if close <= stop:
                self.close_position(f"hjb_long_exit trail={eff_trail:.2f}")
                return True
            if max_hold > 0 and self._bars_held >= max_hold and (close - self._entry_px) < atr_val * min_prog:
                self.close_position(f"hjb_inventory_timeout bars={self._bars_held}")
                return True
        else:
            self._trough = min(self._trough, low)
            stop = min(self._sl_px, self._trough + atr_val * eff_trail)
            if be_m > 0 and (self._entry_px - self._trough) >= atr_val * be_m:
                stop = min(stop, self._entry_px)
            if close >= stop:
                self.close_position(f"hjb_short_exit trail={eff_trail:.2f}")
                return True
            if max_hold > 0 and self._bars_held >= max_hold and (self._entry_px - close) < atr_val * min_prog:
                self.close_position(f"hjb_inventory_timeout bars={self._bars_held}")
                return True

        return False

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        self._bar_idx += 1
        atr_val = float(self.rv.atr[0])
        if atr_val <= 1e-12 or len(self.data) < 3:
            return

        open_px = float(self.data.open[0])
        high = float(self.data.high[0])
        low = float(self.data.low[0])
        close = float(self.data.close[0])
        vol_ratio = float(self.rv.vol_ratio[0])
        prev_vol_ratio = float(self.rv.vol_ratio[-1])
        ema_val = float(self.rv.ema[0])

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

        if self._manage_hjb_exit(pos_sign, high, low, close, atr_val, vol_ratio):
            return

        if vol_ratio >= float(self.param("spike_vol_ratio")):
            self._last_spike_bar = self._bar_idx

        if pos_sign != 0:
            return

        risk_pct = float(self.param("risk_pct"))
        lots = self.atr_unit_size(atr_val, risk_pct) if risk_pct > 0 else int(self.param("lots"))
        sl_m = float(self.param("init_stop_atr"))
        dc_hi = float(self.dc_hi[0])
        dc_lo = float(self.dc_lo[0])

        # 1) Rough volatility cluster breakout leg (trend-aligned)
        bo_thr = float(self.param("breakout_vol_ratio"))
        if vol_ratio >= bo_thr:
            if close > dc_hi and close > ema_val and close > open_px:
                self._sl_px = close - sl_m * atr_val
                if self.open_long(size=lots) is not None:
                    self._entry_px = close
                    self._peak = high
                    self._bars_held = 0
                    self.log(f"RoughVol breakout long vr={vol_ratio:.2f}")
                    return
            if close < dc_lo and close < ema_val and close < open_px:
                self._sl_px = close + sl_m * atr_val
                if self.open_short(size=lots) is not None:
                    self._entry_px = close
                    self._trough = low
                    self._bars_held = 0
                    self.log(f"RoughVol breakout short vr={vol_ratio:.2f}")
                    return

        # 2) Optional power-law volatility decay mean-reversion leg
        if int(self.param("enable_decay_mr")) > 0:
            spike_recent = 1 <= (self._bar_idx - self._last_spike_bar) <= 5
            decaying = vol_ratio < prev_vol_ratio
            mr_dist = float(self.param("mr_atr_dist")) * atr_val
            if spike_recent and decaying:
                if (ema_val - close) >= mr_dist and close > open_px:
                    self._sl_px = low - sl_m * atr_val
                    if self.open_long(size=lots) is not None:
                        self._entry_px = close
                        self._peak = high
                        self._bars_held = 0
                        self.log(f"RoughVol decay MR long vr={vol_ratio:.2f}")
                elif (close - ema_val) >= mr_dist and close < open_px:
                    self._sl_px = high + sl_m * atr_val
                    if self.open_short(size=lots) is not None:
                        self._entry_px = close
                        self._trough = low
                        self._bars_held = 0
                        self.log(f"RoughVol decay MR short vr={vol_ratio:.2f}")
