"""Unified BaseGoldStrategy contract built on Backtrader."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import backtrader as bt

from aulab.data.session import TIMEFRAME_MINUTES
from aulab.domain import (
    INSTRUMENT_PRESETS,
    ExecutionRecord,
    InstrumentCode,
    ParamSpec,
    TradeRecord,
)


def _bt_dt_utc(num: float) -> datetime:
    dt = bt.num2date(num)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


class BaseGoldStrategy(bt.Strategy):
    """Base class for all AuLab strategies (builtin and web-edited).

    Subclasses declare metadata (`strategy_id`, `strategy_name`, `description`,
    `param_specs`), initialize indicators in `on_init()`, and implement trading
    signals in `on_bar()`. Orders submitted on bar close execute at next-bar open.
    """

    strategy_id: str = "custom_strategy"
    strategy_name: str = "Custom Strategy"
    category: str = "自定义"
    description: str = ""
    supported_instruments: tuple[InstrumentCode, ...] = ("AU", "GC", "XAU")
    default_timeframe: str = "15m"
    param_specs: tuple[ParamSpec, ...] = ()

    params = (
        ("instrument", "AU"),
        ("timeframe", "15m"),
        ("contract_size", 1000.0),
        ("margin_mode", "rate"),
        ("margin_rate", 0.12),
        ("fixed_margin", 0.0),
        ("close_on_end", False),
        ("total_bars", 0),
        ("trade_start_ts", None),
        ("user_params", {}),
    )

    def __init__(self) -> None:
        self._instrument: InstrumentCode = self.p.instrument
        self._timeframe: str = str(self.p.timeframe)
        self._contract_size: float = float(self.p.contract_size)
        self._margin_mode: str = str(self.p.margin_mode)
        self._margin_rate: float = float(self.p.margin_rate)
        self._fixed_margin: float = float(self.p.fixed_margin)
        self._close_on_end: bool = bool(self.p.close_on_end)
        self._total_bars: int = int(self.p.total_bars)
        raw_start = self.p.trade_start_ts
        if isinstance(raw_start, datetime):
            self._trade_start_dt: datetime | None = (
                raw_start.replace(tzinfo=UTC) if raw_start.tzinfo is None else raw_start.astimezone(UTC)
            )
        elif isinstance(raw_start, str) and raw_start:
            dt = datetime.fromisoformat(raw_start)
            self._trade_start_dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
        else:
            self._trade_start_dt = None
        self._user_params: dict[str, Any] = dict(self.p.user_params or {})

        self._risk_rules: dict[str, float | None] = {
            "stop_loss_pct": None,
            "take_profit_pct": None,
            "trailing_stop_pct": None,
            "atr_stop_mult": None,
        }
        self._atr_indicator: bt.Indicator | None = None
        self._entry_price: float | None = None
        self._peak_favorable_price: float | None = None
        self._last_pos_sign: int = 0
        self._active_order_ref: int | None = None
        self._chandelier_exit_bar: dict[int, int] = {}

        self.logs: list[str] = []
        self.executions: list[ExecutionRecord] = []
        self.trades: list[TradeRecord] = []
        self.equity_points: list[tuple[datetime, float, float]] = []
        self.signal_events: list[dict[str, Any]] = []
        self.set_tradehistory()

        self.on_init()

    # --- Lifecycle hooks for subclasses ------------------------------------

    def on_init(self) -> None:
        """Override to create Backtrader indicators (`bt.indicators.*`)."""

    def on_bar(self) -> None:
        """Override to evaluate signals on each closed bar."""
        raise NotImplementedError("Strategy must implement on_bar()")

    # --- Parameter & state accessors ---------------------------------------

    def param(self, name: str) -> Any:
        """Read a declared strategy parameter value (user override or ParamSpec default)."""
        if name in self._user_params:
            return self._user_params[name]
        for spec in self.param_specs:
            if spec.name == name:
                return spec.default
        raise KeyError(f"Unknown parameter: {name}")

    def get_position(self) -> float:
        """Signed position size (>0 long, <0 short, 0 flat)."""
        return float(self.position.size)

    def get_equity(self) -> float:
        """Current total portfolio value in the Instrument's native currency."""
        return float(self.broker.getvalue())

    def bar_datetime(self) -> datetime:
        """Current bar timestamp in UTC."""
        return _bt_dt_utc(self.data.datetime[0])

    def log(self, message: str) -> None:
        ts = self.bar_datetime().strftime("%Y-%m-%d %H:%M:%S")
        self.logs.append(f"[{ts}] {message}")

    # --- Session primitives ------------------------------------------------

    def in_session(self) -> bool:
        """Return True if current bar lies inside any Trading Session window."""
        spec = INSTRUMENT_PRESETS[self._instrument].session
        local_t = self.bar_datetime().astimezone(ZoneInfo(spec.timezone)).time()
        for win in spec.windows:
            if win.start == win.end:
                return True
            if win.overnight or win.start > win.end:
                if local_t >= win.start or local_t <= win.end:
                    return True
            elif win.start <= local_t <= win.end:
                return True
        return False

    def is_session_close_bar(self, minutes_before: int = 15) -> bool:
        """Return True when current bar reaches the pre-close exit window.

        Accounts for left-labeled bar duration (`self._timeframe`) and Next-Bar Open
        execution so an exit order fills before the session closes rather than rolling
        into the next trading session.
        """
        spec = INSTRUMENT_PRESETS[self._instrument].session
        local_dt = self.bar_datetime().astimezone(ZoneInfo(spec.timezone))
        # Use day session close when present; otherwise use the overnight session's close (e.g. GC 16:00 CT).
        non_overnight = [w.end for w in spec.windows if not w.overnight]
        close_time = max(non_overnight) if non_overnight else spec.windows[-1].end
        bar_minutes = TIMEFRAME_MINUTES.get(self._timeframe, 15)
        bar_end = local_dt + timedelta(minutes=bar_minutes)
        close_dt = datetime.combine(local_dt.date(), close_time, tzinfo=local_dt.tzinfo)
        effective_lead = timedelta(minutes=max(minutes_before, bar_minutes))
        delta = close_dt - bar_end
        return timedelta(0) <= delta <= effective_lead or local_dt.time() == close_time

    # --- Order & risk primitives -------------------------------------------

    def _margin_per_lot(self) -> float:
        if self._margin_mode == "fixed_per_lot" and self._fixed_margin > 0:
            return float(self._fixed_margin)
        price = float(self.data.close[0])
        return max(1e-9, price * self._contract_size * self._margin_rate)

    def _resolve_size(self, size: float | None, pct: float | None) -> int:
        if size is not None:
            return max(0, int(round(size)))
        if pct is not None:
            margin_per_lot = self._margin_per_lot()
            budget = self.get_equity() * pct
            return max(0, int(budget // margin_per_lot))
        return 1

    def _record_signal(
        self,
        action: str,
        reason: str = "",
        prev_pos: int | None = None,
        target_pos: int | None = None,
    ) -> None:
        if len(self.data) > 0:
            ev: dict[str, Any] = {
                "timestamp": self.bar_datetime(),
                "action": action,
                "price": float(self.data.close[0]),
                "reason": reason,
            }
            if prev_pos is not None:
                ev["prev_pos"] = prev_pos
            if target_pos is not None:
                ev["target_pos"] = target_pos
            self.signal_events.append(ev)

    def open_long(self, size: float | None = None, pct: float | None = None) -> bt.Order | None:
        if self._active_order_ref is not None:
            return None
        lots = self._resolve_size(size, pct)
        if lots <= 0:
            return None
        cur = int(round(self.position.size))
        margin_per_lot = self._margin_per_lot()
        if cur < 0:
            # Reversing from SHORT -> LONG: never let insufficient margin trap the old short open.
            affordable = max(0, int((max(0.0, self.get_equity()) * 0.98) // margin_per_lot))
            if affordable <= 0:
                return self.close_position("margin_insufficient_reverse_close")
            if affordable < lots:
                self.log(f"Margin cap on reversal: reduced long target from {lots} to {affordable} lots")
                lots = affordable
            order = self.order_target_size(target=lots)
            target = lots
        elif cur > 0:
            # Same-side add-on: cap to free cash so pyramiding does not spam Order Margin rejections.
            affordable_add = max(0, int((max(0.0, float(self.broker.getcash())) * 0.98) // margin_per_lot))
            if affordable_add <= 0:
                return None
            if affordable_add < lots:
                lots = affordable_add
            order = self.buy(size=lots)
            target = cur + lots
        else:
            order = self.buy(size=lots)
            target = lots
        if order is not None:
            self._active_order_ref = order.ref
            self._record_signal("BUY", prev_pos=cur, target_pos=target)
        return order

    def open_short(self, size: float | None = None, pct: float | None = None) -> bt.Order | None:
        if self._active_order_ref is not None:
            return None
        lots = self._resolve_size(size, pct)
        if lots <= 0:
            return None
        cur = int(round(self.position.size))
        margin_per_lot = self._margin_per_lot()
        if cur > 0:
            # Reversing from LONG -> SHORT: never let insufficient margin trap the old long open.
            affordable = max(0, int((max(0.0, self.get_equity()) * 0.98) // margin_per_lot))
            if affordable <= 0:
                return self.close_position("margin_insufficient_reverse_close")
            if affordable < lots:
                self.log(f"Margin cap on reversal: reduced short target from {lots} to {affordable} lots")
                lots = affordable
            order = self.order_target_size(target=-lots)
            target = -lots
        elif cur < 0:
            affordable_add = max(0, int((max(0.0, float(self.broker.getcash())) * 0.98) // margin_per_lot))
            if affordable_add <= 0:
                return None
            if affordable_add < lots:
                lots = affordable_add
            order = self.sell(size=lots)
            target = cur - lots
        else:
            order = self.sell(size=lots)
            target = -lots
        if order is not None:
            self._active_order_ref = order.ref
            self._record_signal("SELL", prev_pos=cur, target_pos=target)
        return order

    def close_position(self, reason: str | None = None) -> bt.Order | None:
        if self._active_order_ref is not None or self.position.size == 0:
            return None
        if reason:
            self.log(f"Close position: {reason}")
        cur = int(round(self.position.size))
        order = self.close()
        if order is not None:
            self._active_order_ref = order.ref
            self._record_signal("CLOSE", reason or "", prev_pos=cur, target_pos=0)
        return order

    def set_target_position(self, target: int, reason: str = "") -> bt.Order | None:
        """Adjust net position toward `target` signed lots on next-bar open."""
        if self._active_order_ref is not None:
            return None
        cur = int(round(self.position.size))
        if target == cur:
            return None
        if target == 0:
            return self.close_position(reason or "net_flat")
        order = self.order_target_size(target=target)
        if order is not None:
            self._active_order_ref = order.ref
            self._record_signal("BUY" if target > cur else "SELL", reason, prev_pos=cur, target_pos=target)
        return order

    def is_placeholder_bar(self) -> bool:
        """Return True for zero-volume holiday/session placeholder bars on futures."""
        return self._instrument in ("AU", "GC") and float(self.data.volume[0]) <= 0

    def atr_unit_size(self, atr: float, risk_pct: float, min_lots: int = 0) -> int:
        """Whole lots for which a one-ATR move consumes risk_pct percent of equity, capped by margin."""
        if atr <= 0 or risk_pct <= 0:
            return 0
        equity = self.get_equity()
        if equity <= 0:
            return 0
        raw_lots = int(equity * risk_pct / 100 / (atr * self._contract_size))
        margin_per_lot = self._margin_per_lot()
        # Cap to 95% of equity margin capacity so low-ATR bars never trigger whole-order Margin rejection.
        max_affordable = max(0, int((equity * 0.95) // margin_per_lot))
        if max_affordable <= 0:
            return 0
        return min(max(min_lots, raw_lots), max_affordable)

    def trade_chandelier_signal(
        self, direction: int, size: int, stop_distance: float, reentry_bars: int
    ) -> None:
        """Trade a directional signal with a close-based Chandelier exit and re-entry filter."""
        close = self.data.close[0]
        position = self.get_position()
        if position and self._peak_favorable_price is not None:
            side = 1 if position > 0 else -1
            retreat = side * (self._peak_favorable_price - close)
            if retreat > 0 and retreat >= stop_distance:
                if self.close_position("chandelier_stop") is not None:
                    self._chandelier_exit_bar[side] = len(self.data)
                return

        if not direction or size < 1 or direction * position > 0:
            return
        exit_bar = self._chandelier_exit_bar.get(direction)
        if exit_bar is not None and len(self.data) - exit_bar <= reentry_bars:
            if len(self.data) <= reentry_bars:
                return
            if direction > 0 and close <= max(self.data.high.get(ago=-1, size=reentry_bars)):
                return
            if direction < 0 and close >= min(self.data.low.get(ago=-1, size=reentry_bars)):
                return

        if direction > 0:
            self.open_long(size=size)
        else:
            self.open_short(size=size)

    def set_risk_rules(
        self,
        stop_loss_pct: float | None = None,
        take_profit_pct: float | None = None,
        trailing_stop_pct: float | None = None,
        atr_stop_mult: float | None = None,
        atr_period: int = 14,
    ) -> None:
        """Configure managed stop-loss / take-profit rules checked on each bar close."""
        self._risk_rules["stop_loss_pct"] = stop_loss_pct
        self._risk_rules["take_profit_pct"] = take_profit_pct
        self._risk_rules["trailing_stop_pct"] = trailing_stop_pct
        self._risk_rules["atr_stop_mult"] = atr_stop_mult
        if atr_stop_mult is not None and self._atr_indicator is None:
            self._atr_indicator = bt.indicators.ATR(self.data, period=atr_period)

    # --- Internal Backtrader integration -----------------------------------

    def _apply_risk_rules(self) -> bool:
        pos_size = self.position.size
        if pos_size == 0 or self._entry_price is None or self._active_order_ref is not None:
            return False

        price = float(self.data.close[0])
        is_long = pos_size > 0
        if self._peak_favorable_price is None:
            self._peak_favorable_price = price
        elif is_long:
            self._peak_favorable_price = max(self._peak_favorable_price, price)
        else:
            self._peak_favorable_price = min(self._peak_favorable_price, price)

        pnl_pct = (price - self._entry_price) / self._entry_price if is_long else (self._entry_price - price) / self._entry_price

        sl = self._risk_rules["stop_loss_pct"]
        if sl is not None and pnl_pct <= -sl:
            self.close_position(f"stop_loss ({pnl_pct:.2%})")
            return True

        tp = self._risk_rules["take_profit_pct"]
        if tp is not None and pnl_pct >= tp:
            self.close_position(f"take_profit ({pnl_pct:.2%})")
            return True

        tsl = self._risk_rules["trailing_stop_pct"]
        if tsl is not None and self._peak_favorable_price:
            drawback = (
                (self._peak_favorable_price - price) / self._peak_favorable_price
                if is_long
                else (price - self._peak_favorable_price) / self._peak_favorable_price
            )
            if drawback >= tsl:
                self.close_position(f"trailing_stop ({drawback:.2%})")
                return True

        atr_mult = self._risk_rules["atr_stop_mult"]
        if atr_mult is not None and self._atr_indicator is not None and len(self._atr_indicator) > 0:
            atr_val = float(self._atr_indicator[0])
            stop_dist = atr_val * atr_mult
            if (is_long and price <= self._entry_price - stop_dist) or (
                not is_long and price >= self._entry_price + stop_dist
            ):
                self.close_position(f"atr_stop (dist={stop_dist:.2f})")
                return True

        return False

    def next(self) -> None:
        # Allow indicators to burn in on pre-roll bars without trading or polluting metrics.
        if self._trade_start_dt is not None and self.bar_datetime() < self._trade_start_dt:
            return
        self.equity_points.append((self.bar_datetime(), self.get_equity(), float(self.broker.getcash())))
        if self._close_on_end and self._total_bars >= 2 and len(self.data) >= self._total_bars - 1:
            if len(self.data) == self._total_bars - 1 and self.position.size != 0:
                self.close_position("end_of_backtest_close")
            return
        if not self._apply_risk_rules():
            self.on_bar()

    def notify_order(self, order: bt.Order) -> None:
        if order.status in (order.Submitted, order.Accepted):
            return
        if order.ref == self._active_order_ref:
            self._active_order_ref = None

        if order.status == order.Completed:
            exec_dt = _bt_dt_utc(order.executed.dt)
            side = "BUY" if order.isbuy() else "SELL"
            self.executions.append(
                ExecutionRecord(
                    timestamp=exec_dt,
                    side=side,
                    price=float(order.executed.price),
                    size=abs(float(order.executed.size)),
                    commission=float(order.executed.comm),
                    value=abs(float(order.executed.value)),
                    slippage_cost=float(order.info.get("slippage_cost", 0.0)),
                )
            )
            if self.position.size == 0:
                self._entry_price = None
                self._peak_favorable_price = None
                self._last_pos_sign = 0
            else:
                new_sign = 1 if self.position.size > 0 else -1
                self._entry_price = float(self.position.price)
                # Preserve trailing-stop peak across same-side scale-in / partial close; reset only on fresh open/flip.
                if new_sign != self._last_pos_sign or self._peak_favorable_price is None:
                    self._peak_favorable_price = float(order.executed.price)
                self._last_pos_sign = new_sign
        elif order.status in (order.Margin, order.Rejected, order.Canceled):
            self.log(f"Order {order.getstatusname()}: size={order.created.size}")

    def notify_trade(self, trade: bt.Trade) -> None:
        if not trade.isclosed:
            return
        open_dt = _bt_dt_utc(trade.dtopen)
        close_dt = _bt_dt_utc(trade.dtclose)
        size = max(abs(fill.status.size) for fill in trade.history)
        direction = "LONG" if trade.long else "SHORT"
        entry_px = float(trade.price)
        exits = [fill.event for fill in trade.history if (fill.event.size < 0) == trade.long]
        exit_px = sum(fill.price * fill.size for fill in exits) / sum(fill.size for fill in exits)
        self.trades.append(
            TradeRecord(
                entry_time=open_dt,
                exit_time=close_dt,
                direction=direction,
                size=size,
                entry_price=entry_px,
                exit_price=exit_px,
                gross_pnl=float(trade.pnl),
                net_pnl=float(trade.pnlcomm),
                commission=float(trade.commission),
                bars_held=int(trade.barlen),
            )
        )
