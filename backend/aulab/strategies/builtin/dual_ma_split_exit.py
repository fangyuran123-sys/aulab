"""Dual Moving Average entry with fast-MA split exit (decoupled from slow reversal)."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class DualMaSplitExitStrategy(BaseGoldStrategy):
    strategy_id = "builtin_dual_ma_split_exit"
    strategy_name = "双均线 + 快慢线分离出场"
    category = "趋势跟踪"
    description = (
        "慢线同向时以快慢均线交叉稳健入场；持仓后改用更敏感的出场均线连续确认平仓落袋，"
        "不再等待慢线死叉/金叉，平仓后保持空仓直至下次明确信号。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="fast_period", label="入场快线周期", type="int", default=20, min=2, max=100, step=1),
        ParamSpec(name="slow_period", label="入场慢线周期", type="int", default=60, min=5, max=300, step=1),
        ParamSpec(name="exit_period", label="出场均线周期", type="int", default=12, min=3, max=100, step=1),
        ParamSpec(name="exit_confirm_bars", label="出场确认柱数", type="int", default=2, min=1, max=5, step=1),
        ParamSpec(name="atr_period", label="保护止损 ATR 周期", type="int", default=14, min=5, max=60, step=1),
        ParamSpec(name="atr_stop_mult", label="保护止损 ATR 倍数", type="float", default=2.5, min=0.5, max=8.0, step=0.5),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50, step=1),
    )

    def on_init(self) -> None:
        self.fast = bt.indicators.EMA(self.data.close, period=int(self.param("fast_period")))
        self.slow = bt.indicators.EMA(self.data.close, period=int(self.param("slow_period")))
        self.exit_ma = bt.indicators.EMA(self.data.close, period=int(self.param("exit_period")))
        self.crossover = bt.indicators.CrossOver(self.fast, self.slow)
        self.set_risk_rules(
            atr_stop_mult=float(self.param("atr_stop_mult")),
            atr_period=int(self.param("atr_period")),
        )
        self._breach_count: int = 0
        self._last_pos_sign: int = 0

    def on_bar(self) -> None:
        pos = self.get_position()
        pos_sign = 1 if pos > 0 else (-1 if pos < 0 else 0)
        if pos_sign != self._last_pos_sign:
            self._breach_count = 0
            self._last_pos_sign = pos_sign

        close_px = float(self.data.close[0])
        exit_px = float(self.exit_ma[0])
        confirm_bars = int(self.param("exit_confirm_bars"))

        if pos > 0:
            self._breach_count = self._breach_count + 1 if close_px < exit_px else 0
            if self._breach_count >= confirm_bars:
                self.close_position(f"split_exit_long ({confirm_bars} bars below EMA)")
            return

        if pos < 0:
            self._breach_count = self._breach_count + 1 if close_px > exit_px else 0
            if self._breach_count >= confirm_bars:
                self.close_position(f"split_exit_short ({confirm_bars} bars above EMA)")
            return

        # Flat: enter only when crossover aligns with slow EMA slope over last 3 bars.
        lots = int(self.param("lots"))
        if len(self.slow) < 4:
            return
        slow_slope = float(self.slow[0]) - float(self.slow[-3])
        if self.crossover[0] > 0 and slow_slope > 0:
            self.open_long(size=lots)
        elif self.crossover[0] < 0 and slow_slope < 0:
            self.open_short(size=lots)
