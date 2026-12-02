"""Strict non-look-ahead Chan Theory ZhongShu breakout + 3rd Buy/Sell pullback strategy."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class ChanZhongShuTracker:
    """Online Chan Theory state machine: K-line inclusion, confirmed fractals, Bi, and ZhongShu.

    Strictly processes one closed bar at a time with zero look-ahead bias.
    """

    def __init__(self, min_bi_bars: int = 4) -> None:
        self.min_bi_bars = max(2, int(min_bi_bars))
        self.bar_idx = 0
        self.merged: list[tuple[float, float, int]] = []  # (high, low, bar_idx)
        self.incl_dir = 0
        self.pivots: list[tuple[int, float, int]] = []  # (kind +1/-1, price, merged_bar_idx)
        self.zs: tuple[float, float, float, float] | None = None  # (zg, zd, gg, dd)
        self.leave_dir = 0
        self.zs_traded = False

    def _push_merged(self, high: float, low: float) -> bool:
        idx = self.bar_idx
        if not self.merged:
            self.merged.append((high, low, idx))
            return True

        prev_h, prev_l, _ = self.merged[-1]
        if (prev_h >= high and prev_l <= low) or (high >= prev_h and low <= prev_l):
            if self.incl_dir >= 0:
                self.merged[-1] = (max(prev_h, high), max(prev_l, low), idx)
            else:
                self.merged[-1] = (min(prev_h, high), min(prev_l, low), idx)
            return False

        if high > prev_h and low > prev_l:
            self.incl_dir = 1
        elif high < prev_h and low < prev_l:
            self.incl_dir = -1

        self.merged.append((high, low, idx))
        if len(self.merged) > 200:
            self.merged = self.merged[-200:]
        return True

    def _update_pivots_and_zs(self) -> tuple[int, float] | None:
        if len(self.merged) < 3:
            return None

        h1, l1, _ = self.merged[-3]
        h2, l2, i2 = self.merged[-2]
        h3, l3, _ = self.merged[-1]

        frac: tuple[int, float] | None = None
        if h2 > h1 and h2 > h3 and l2 > l1 and l2 > l3:
            frac = (1, h2)
        elif l2 < l1 and l2 < l3 and h2 < h1 and h2 < h3:
            frac = (-1, l2)

        if frac is None:
            return None

        kind, px = frac
        if not self.pivots:
            self.pivots.append((kind, px, i2))
            return frac

        last_kind, last_px, last_idx = self.pivots[-1]
        if kind == last_kind:
            if (kind == 1 and px > last_px) or (kind == -1 and px < last_px):
                self.pivots[-1] = (kind, px, i2)
            return frac

        if (i2 - last_idx) >= self.min_bi_bars and (
            (kind == 1 and px > last_px) or (kind == -1 and px < last_px)
        ):
            self.pivots.append((kind, px, i2))
            if len(self.pivots) > 40:
                self.pivots = self.pivots[-40:]
            if len(self.pivots) >= 4:
                p0, p1, p2, p3 = self.pivots[-4], self.pivots[-3], self.pivots[-2], self.pivots[-1]
                s_hi = (max(p0[1], p1[1]), max(p1[1], p2[1]), max(p2[1], p3[1]))
                s_lo = (min(p0[1], p1[1]), min(p1[1], p2[1]), min(p2[1], p3[1]))
                zg, zd = min(s_hi), max(s_lo)
                if zg > zd:
                    self.zs = (zg, zd, max(s_hi), min(s_lo))
                    self.leave_dir = 0
                    self.zs_traded = False
        return frac

    def step(
        self,
        high: float,
        low: float,
        close: float,
        atr_val: float,
        break_atr: float,
    ) -> tuple[tuple[int, float] | None, tuple[float, float, float, float] | None, int]:
        """Advance state by one closed bar and return `(fractal, zs, leave_dir)`."""
        self.bar_idx += 1
        new_bar = self._push_merged(high, low)
        frac = self._update_pivots_and_zs() if new_bar else None

        if self.zs is not None and atr_val > 0:
            zg, zd, _, _ = self.zs
            if close > zg + break_atr * atr_val:
                self.leave_dir = 1
            elif close < zd - break_atr * atr_val:
                self.leave_dir = -1

        return frac, self.zs, self.leave_dir


class ChanZhongShuStrategy(BaseGoldStrategy):
    strategy_id = "builtin_chan_zhongshu"
    strategy_name = "缠论中枢突破回踩 (三买/三卖)"
    category = "趋势跟踪"
    description = (
        "严格无未来函数的缠论结构化策略：实时处理 K 线包含并识别确认分型与笔，"
        "由连续三笔重叠区间客观构建中枢 (ZG/ZD)。价格放量脱离中枢后回踩不破"
        "中枢边界且形成反向确认分型时触发三买/三卖，并配合结构止损与 ATR 吊灯追踪。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="min_bi_bars", label="最小成笔跨度(合并K线)", type="int", default=4, min=2, max=12),
        ParamSpec(name="break_atr", label="脱离中枢 ATR 倍数", type="float", default=0.8, min=0.1, max=3.0, step=0.1),
        ParamSpec(name="zs_tol_atr", label="回踩边界容差 ATR", type="float", default=0.2, min=0.0, max=1.0, step=0.05),
        ParamSpec(name="stop_atr", label="结构初始止损 ATR", type="float", default=2.0, min=0.5, max=6.0, step=0.25),
        ParamSpec(name="trail_atr", label="吊灯移动止损 ATR", type="float", default=5.0, min=1.0, max=10.0, step=0.25),
        ParamSpec(name="ema_filter", label="宏观均线过滤(0=关闭)", type="int", default=0, min=0, max=300, step=10),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50),
        ParamSpec(name="risk_pct", label="每 ATR 权益占比%(0=固定手数)", type="float", default=0.0, min=0.0, max=5.0, step=0.05),
    )

    def on_init(self) -> None:
        self.atr = bt.ind.ATR(self.data, period=int(self.param("atr_period")))
        ema_p = int(self.param("ema_filter"))
        self.ema = bt.ind.EMA(self.data.close, period=ema_p) if ema_p > 0 else None
        self.tracker = ChanZhongShuTracker(min_bi_bars=int(self.param("min_bi_bars")))
        self._struct_stop = 0.0
        self._trail_peak = 0.0
        self._trail_trough = 0.0
        self._last_pos_sign = 0

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return

        high = float(self.data.high[0])
        low = float(self.data.low[0])
        close = float(self.data.close[0])
        atr_val = float(self.atr[0])
        if atr_val <= 0:
            return

        frac, zs, leave_dir = self.tracker.step(
            high=high,
            low=low,
            close=close,
            atr_val=atr_val,
            break_atr=float(self.param("break_atr")),
        )

        pos = self.get_position()
        pos_sign = 1 if pos > 0 else (-1 if pos < 0 else 0)
        if pos_sign != self._last_pos_sign:
            self._trail_peak = close
            self._trail_trough = close
            self._last_pos_sign = pos_sign

        trail_atr = float(self.param("trail_atr"))
        if pos_sign > 0:
            self._trail_peak = max(self._trail_peak, close)
            stop_px = max(self._struct_stop, self._trail_peak - atr_val * trail_atr)
            if close <= stop_px:
                self.close_position(f"chan_3b_exit @ {stop_px:.2f}")
                return
        elif pos_sign < 0:
            self._trail_trough = min(self._trail_trough, close)
            stop_px = min(self._struct_stop, self._trail_trough + atr_val * trail_atr)
            if close >= stop_px:
                self.close_position(f"chan_3s_exit @ {stop_px:.2f}")
                return

        if zs is None or self.tracker.zs_traded or frac is None:
            return

        zg, zd, _, _ = zs
        tol = float(self.param("zs_tol_atr")) * atr_val
        stop_atr = float(self.param("stop_atr"))
        risk_pct = float(self.param("risk_pct"))
        lots = self.atr_unit_size(atr_val, risk_pct) if risk_pct > 0 else int(self.param("lots"))
        ema_ok_long = self.ema is None or close > float(self.ema[0])
        ema_ok_short = self.ema is None or close < float(self.ema[0])

        if leave_dir == 1 and frac[0] == -1 and ema_ok_long:
            if frac[1] >= zg - tol and close > frac[1] and pos_sign <= 0:
                self._struct_stop = min(zg, frac[1]) - stop_atr * atr_val
                if self.open_long(size=lots) is not None:
                    self._trail_peak = close
                    self.tracker.zs_traded = True
        elif leave_dir == -1 and frac[0] == 1 and ema_ok_short:
            if frac[1] <= zd + tol and close < frac[1] and pos_sign >= 0:
                self._struct_stop = max(zd, frac[1]) + stop_atr * atr_val
                if self.open_short(size=lots) is not None:
                    self._trail_trough = close
                    self.tracker.zs_traded = True
