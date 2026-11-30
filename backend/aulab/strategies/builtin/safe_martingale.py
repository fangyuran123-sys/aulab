"""Controlled anti-fragile Martingale: macro trend filter + capped layers + ATR spacing + hard equity stop."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class SafeMartingaleStrategy(BaseGoldStrategy):
    strategy_id = "builtin_safe_martingale"
    strategy_name = "安全改良马丁 (顺势限层+硬熔断)"
    category = "均值回归"
    description = (
        "仅顺 EMA 大周期主方向做回调/反弹建仓（不在大单边中逆势死扛），"
        "按 ATR 动态间距温和加仓、严格封顶最大层数，均价整体达标止盈，并设整组净值回撤硬熔断保护。"
    )
    default_timeframe = "15m"
    param_specs = (
        ParamSpec(name="ema_filter_period", label="宏观顺势 EMA(0关闭)", type="int", default=200, min=0, max=400, step=20),
        ParamSpec(name="rsi_period", label="入场 RSI 周期", type="int", default=14, min=5, max=30, step=1),
        ParamSpec(name="entry_rsi_low", label="多头回调 RSI 上限", type="int", default=40, min=20, max=60, step=2),
        ParamSpec(name="entry_rsi_high", label="空头反弹 RSI 下限", type="int", default=54, min=40, max=80, step=2),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=5, max=40, step=1),
        ParamSpec(name="step_atr", label="加仓间距 ATR 倍数", type="float", default=1.2, min=0.5, max=5.0, step=0.2),
        ParamSpec(name="tp_atr", label="整组均价止盈 ATR 倍数", type="float", default=1.0, min=0.3, max=4.0, step=0.1),
        ParamSpec(name="max_layers", label="最大加仓层数封顶", type="int", default=4, min=1, max=8, step=1),
        ParamSpec(name="size_mult", label="加仓倍率(1.0等手/1.5温和)", type="float", default=1.0, min=1.0, max=2.0, step=0.25),
        ParamSpec(name="max_group_loss_pct", label="整组最大亏损熔断(%)", type="float", default=8.0, min=1.0, max=20.0, step=0.5),
        ParamSpec(name="cooldown_bars", label="熔断后冷静期(根)", type="int", default=8, min=0, max=40, step=2),
        ParamSpec(name="base_lots", label="首层手数", type="int", default=1, min=1, max=20, step=1),
    )

    def on_init(self) -> None:
        ema_p = int(self.param("ema_filter_period"))
        self.macro_ema = bt.indicators.EMA(self.data.close, period=ema_p) if ema_p > 0 else None
        self.rsi = bt.indicators.RSI(self.data.close, period=int(self.param("rsi_period")))
        self.atr = bt.indicators.ATR(self.data, period=int(self.param("atr_period")))

        self._layers: int = 0
        self._last_entry_px: float | None = None
        self._group_start_equity: float | None = None
        self._cooldown: int = 0
        self._was_flat: bool = True

    def _layer_lots(self, next_layer_idx: int) -> int:
        base = int(self.param("base_lots"))
        mult = float(self.param("size_mult"))
        return max(1, int(round(base * (mult**next_layer_idx))))

    def on_bar(self) -> None:
        if not self.in_session():
            return
        if self._instrument in ("AU", "GC") and float(self.data.volume[0]) <= 0:
            return

        pos = self.get_position()
        close_px = float(self.data.close[0])
        atr_val = max(1e-6, float(self.atr[0]))

        if pos == 0:
            if not self._was_flat:
                self._layers = 0
                self._last_entry_px = None
                self._group_start_equity = None
                self._was_flat = True
            if self._cooldown > 0:
                self._cooldown -= 1
                return

            rsi_val = float(self.rsi[0])
            macro_val = float(self.macro_ema[0]) if self.macro_ema is not None else None
            allow_long = macro_val is None or close_px >= macro_val
            allow_short = macro_val is None or close_px <= macro_val

            if allow_long and rsi_val <= float(self.param("entry_rsi_low")):
                if self.open_long(size=int(self.param("base_lots"))) is not None:
                    self._layers = 1
                    self._last_entry_px = close_px
                    self._group_start_equity = self.get_equity()
                    self._was_flat = False
            elif allow_short and rsi_val >= float(self.param("entry_rsi_high")):
                if self.open_short(size=int(self.param("base_lots"))) is not None:
                    self._layers = 1
                    self._last_entry_px = close_px
                    self._group_start_equity = self.get_equity()
                    self._was_flat = False
            return

        self._was_flat = False
        avg_px = float(self.position.price)
        tp_dist = atr_val * float(self.param("tp_atr"))
        step_dist = atr_val * float(self.param("step_atr"))
        max_layers = int(self.param("max_layers"))
        max_loss_pct = float(self.param("max_group_loss_pct"))

        # Hard circuit breaker on basket drawdown from group start equity.
        start_eq = self._group_start_equity or self.get_equity()
        if start_eq > 0 and max_loss_pct > 0:
            cur_eq = self.get_equity()
            if (start_eq - cur_eq) / start_eq * 100.0 >= max_loss_pct:
                self.close_position(f"martingale_equity_stop @ {close_px:.2f}")
                self._cooldown = int(self.param("cooldown_bars"))
                return

        if pos > 0:
            if close_px >= avg_px + tp_dist:
                self.close_position(f"martingale_long_tp @ {close_px:.2f} (layers={self._layers})")
                return
            anchor = self._last_entry_px if self._last_entry_px is not None else avg_px
            if self._layers < max_layers and close_px <= anchor - step_dist:
                add_lots = self._layer_lots(self._layers)
                if self.open_long(size=add_lots) is not None:
                    self._layers += 1
                    self._last_entry_px = close_px
            return

        if pos < 0:
            if close_px <= avg_px - tp_dist:
                self.close_position(f"martingale_short_tp @ {close_px:.2f} (layers={self._layers})")
                return
            anchor = self._last_entry_px if self._last_entry_px is not None else avg_px
            if self._layers < max_layers and close_px >= anchor + step_dist:
                add_lots = self._layer_lots(self._layers)
                if self.open_short(size=add_lots) is not None:
                    self._layers += 1
                    self._last_entry_px = close_px
