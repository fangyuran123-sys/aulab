"""True Opening Range Breakout (ORB) strategy anchored to each Trading Session open."""

from datetime import date

import backtrader as bt

from aulab.data.session import assign_trading_day
from aulab.sdk import BaseGoldStrategy, ParamSpec


class IntradayOrbStrategy(BaseGoldStrategy):
    strategy_id = "builtin_intraday_orb"
    strategy_name = "开盘区间突破 (ORB)"
    category = "日内突破"
    description = (
        "统计每个交易日开盘后前 K 根 Bar 形成的开盘箱体高低点（Opening Range），"
        "突破箱体上/下沿顺势入场，结合 ATR 止损保本与每日限次，收盘前强平。"
    )
    default_timeframe = "15m"
    param_specs = (
        ParamSpec(name="range_bars", label="开盘箱体柱数", type="int", default=4, min=1, max=24, step=1),
        ParamSpec(name="max_range_atr", label="最大箱体/ATR倍数(0不限)", type="float", default=3.0, min=0.0, max=10.0, step=0.5),
        ParamSpec(name="max_trades_per_day", label="每日最多开仓次数", type="int", default=1, min=1, max=5, step=1),
        ParamSpec(name="close_before_min", label="收盘前强平(分)", type="int", default=15, min=0, max=60, step=5),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60, step=1),
        ParamSpec(name="atr_stop_mult", label="ATR 止损倍数", type="float", default=2.0, min=0.5, max=6.0, step=0.25),
        ParamSpec(name="breakeven_atr", label="保本触发 ATR 倍数", type="float", default=1.2, min=0.0, max=5.0, step=0.2),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        self.atr = bt.indicators.ATR(self.data, period=int(self.param("atr_period")))
        self._cur_day: date | None = None
        self._bars_in_day: int = 0
        self._range_high: float | None = None
        self._range_low: float | None = None
        self._trades_today: int = 0
        self._trail_anchor: float | None = None
        self._last_pos_sign: int = 0

    def on_bar(self) -> None:
        trading_day = assign_trading_day(self.bar_datetime(), self._instrument)
        if trading_day != self._cur_day:
            self._cur_day = trading_day
            self._bars_in_day = 0
            self._range_high = None
            self._range_low = None
            self._trades_today = 0

        pos = self.get_position()
        pos_sign = 1 if pos > 0 else (-1 if pos < 0 else 0)
        if pos_sign != self._last_pos_sign:
            self._trail_anchor = None
            self._last_pos_sign = pos_sign

        if self.is_session_close_bar(minutes_before=int(self.param("close_before_min"))):
            if pos != 0:
                self.close_position("orb session close flat")
            return

        if not self.in_session():
            return
        if self._instrument in ("AU", "GC") and float(self.data.volume[0]) <= 0:
            return

        self._bars_in_day += 1
        high_px = float(self.data.high[0])
        low_px = float(self.data.low[0])
        close_px = float(self.data.close[0])
        atr_val = float(self.atr[0])
        range_bars = int(self.param("range_bars"))

        # Phase 1: build the Opening Range over the first `range_bars` active bars of the day.
        if self._bars_in_day <= range_bars:
            self._range_high = high_px if self._range_high is None else max(self._range_high, high_px)
            self._range_low = low_px if self._range_low is None else min(self._range_low, low_px)
            return

        # Phase 2: manage open position with ATR stop + breakeven protection.
        if pos > 0:
            entry_px = float(self.position.price)
            self._trail_anchor = max(self._trail_anchor or entry_px, high_px)
            stop_px = entry_px - atr_val * float(self.param("atr_stop_mult"))
            be_atr = float(self.param("breakeven_atr"))
            if be_atr > 0 and (self._trail_anchor - entry_px) >= atr_val * be_atr:
                stop_px = max(stop_px, entry_px)
            if close_px <= stop_px:
                self.close_position(f"orb_long_exit @ {stop_px:.2f}")
            return

        if pos < 0:
            entry_px = float(self.position.price)
            self._trail_anchor = min(self._trail_anchor or entry_px, low_px)
            stop_px = entry_px + atr_val * float(self.param("atr_stop_mult"))
            be_atr = float(self.param("breakeven_atr"))
            if be_atr > 0 and (entry_px - self._trail_anchor) >= atr_val * be_atr:
                stop_px = min(stop_px, entry_px)
            if close_px >= stop_px:
                self.close_position(f"orb_short_exit @ {stop_px:.2f}")
            return

        # Phase 3: enter on breakout of today's Opening Range.
        if self._range_high is None or self._range_low is None:
            return
        if self._trades_today >= int(self.param("max_trades_per_day")):
            return

        max_range_atr = float(self.param("max_range_atr"))
        if max_range_atr > 0 and (self._range_high - self._range_low) > atr_val * max_range_atr:
            return

        lots = int(self.param("lots"))
        if close_px > self._range_high:
            if self.open_long(size=lots) is not None:
                self._trades_today += 1
        elif close_px < self._range_low:
            if self.open_short(size=lots) is not None:
                self._trades_today += 1
