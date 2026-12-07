"""Intraday rolling breakout with daily trade cap, futures zero-volume filter, and ATR risk lock."""

from datetime import date

import backtrader as bt

from aulab.data.session import assign_trading_day, is_monday_open_blackout
from aulab.sdk import BaseGoldStrategy, ParamSpec


class IntradayBreakoutAtrStrategy(BaseGoldStrategy):
    strategy_id = "builtin_intraday_breakout_atr"
    strategy_name = "日内突破 + 每日限次 + ATR风控"
    category = "日内突破"
    description = (
        "在交易时段内跟踪 N 根 K 线高低点突破，限制每个交易日最大开仓次数、"
        "过滤周一开盘首小时跳空薄流动性与期货零成交量假K线，采用 ATR 动态止损与浮盈保本/移动保护，收盘前强平不过夜。"
    )
    default_timeframe = "15m"
    param_specs = (
        ParamSpec(name="lookback", label="突破回看根数", type="int", default=12, min=3, max=100, step=1),
        ParamSpec(name="max_trades_per_day", label="每日最多开仓次数", type="int", default=1, min=1, max=10, step=1),
        ParamSpec(name="close_before_min", label="收盘前强平(分)", type="int", default=15, min=0, max=60, step=5),
        ParamSpec(
            name="skip_monday_open_min",
            label="周一开盘禁开(分)",
            type="int",
            default=60,
            min=0,
            max=180,
            step=15,
            description="跳过周一开盘后薄流动性跳空时段（XAU/GC 按美东周日18:00起算，自动适配夏/冬令时；0禁用）",
        ),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=60, step=1),
        ParamSpec(name="atr_stop_mult", label="ATR 止损倍数", type="float", default=2.5, min=0.5, max=6.0, step=0.25),
        ParamSpec(name="breakeven_atr", label="保本触发 ATR 倍数", type="float", default=2.0, min=0.0, max=5.0, step=0.2),
        ParamSpec(name="breakeven_offset", label="保本点差缓冲(价差)", type="float", default=1.0, min=0.0, max=10.0, step=0.2),
        ParamSpec(name="trail_atr", label="移动回撤 ATR 倍数(0禁用)", type="float", default=0.0, min=0.0, max=6.0, step=0.25),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        lookback = int(self.param("lookback"))
        self.highest = bt.indicators.Highest(self.data.high(-1), period=lookback)
        self.lowest = bt.indicators.Lowest(self.data.low(-1), period=lookback)
        self.atr = bt.indicators.ATR(self.data, period=int(self.param("atr_period")))

        self._cur_day: date | None = None
        self._trades_today: int = 0
        self._trail_anchor: float | None = None
        self._last_pos_sign: int = 0

    def on_bar(self) -> None:
        trading_day = assign_trading_day(self.bar_datetime(), self._instrument)
        if trading_day != self._cur_day:
            self._cur_day = trading_day
            self._trades_today = 0

        pos = self.get_position()
        pos_sign = 1 if pos > 0 else (-1 if pos < 0 else 0)
        if pos_sign != self._last_pos_sign:
            self._trail_anchor = None
            self._last_pos_sign = pos_sign

        if self.is_session_close_bar(minutes_before=int(self.param("close_before_min"))):
            if pos != 0:
                self.close_position("session close flat")
            return

        atr_val = float(self.atr[0])
        close_px = float(self.data.close[0])
        high_px = float(self.data.high[0])
        low_px = float(self.data.low[0])
        stop_mult = float(self.param("atr_stop_mult"))
        be_atr = float(self.param("breakeven_atr"))
        be_offset = float(self.param("breakeven_offset"))
        trail_atr = float(self.param("trail_atr"))

        if pos > 0:
            entry_px = float(self.position.price)
            self._trail_anchor = max(self._trail_anchor or entry_px, high_px)
            stop_px = entry_px - atr_val * stop_mult
            if be_atr > 0 and (self._trail_anchor - entry_px) >= atr_val * be_atr:
                stop_px = max(stop_px, entry_px + be_offset)
            if trail_atr > 0:
                stop_px = max(stop_px, self._trail_anchor - atr_val * trail_atr)
            if close_px <= stop_px:
                self.close_position(f"atr_long_exit @ {stop_px:.2f}")
            return

        if pos < 0:
            entry_px = float(self.position.price)
            self._trail_anchor = min(self._trail_anchor or entry_px, low_px)
            stop_px = entry_px + atr_val * stop_mult
            if be_atr > 0 and (entry_px - self._trail_anchor) >= atr_val * be_atr:
                stop_px = min(stop_px, entry_px - be_offset)
            if trail_atr > 0:
                stop_px = min(stop_px, self._trail_anchor + atr_val * trail_atr)
            if close_px >= stop_px:
                self.close_position(f"atr_short_exit @ {stop_px:.2f}")
            return

        if not self.in_session():
            return
        # Skip zero-volume placeholder bars on futures (spot XAU OTC feeds carry volume=0).
        if self._instrument in ("AU", "GC") and float(self.data.volume[0]) <= 0:
            return
        if self._trades_today >= int(self.param("max_trades_per_day")):
            return
        skip_monday_min = int(self.param("skip_monday_open_min"))
        if skip_monday_min > 0 and is_monday_open_blackout(
            self.bar_datetime(), self._instrument, blackout_minutes=skip_monday_min
        ):
            return

        lots = int(self.param("lots"))
        if close_px > float(self.highest[0]):
            if self.open_long(size=lots) is not None:
                self._trades_today += 1
        elif close_px < float(self.lowest[0]):
            if self.open_short(size=lots) is not None:
                self._trades_today += 1
