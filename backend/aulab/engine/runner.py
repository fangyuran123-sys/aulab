"""Backtrader execution engine, AST safety validator, and performance calculator."""

from __future__ import annotations

import ast
import math
from datetime import datetime
from typing import Any

import backtrader as bt
import numpy as np
import pandas as pd

from aulab.data.session import add_trading_day_column
from aulab.domain import (
    INSTRUMENT_PRESETS,
    BacktestResult,
    EquityPoint,
    InstrumentCode,
    ParamSpec,
    PerformanceMetrics,
    RolloverEvent,
    TradingCostModel,
)
from aulab.sdk.strategy import BaseGoldStrategy

ALLOWED_IMPORT_ROOTS = {
    "aulab",
    "backtrader",
    "datetime",
    "math",
    "numpy",
    "pandas",
    "pandas_ta",
    "statistics",
    "talib",
    "typing",
    "zoneinfo",
}

FORBIDDEN_CALLS = {"__import__", "compile", "eval", "exec", "open"}


class StrategyValidationError(ValueError):
    """Raised when user-authored strategy code fails AST or contract checks."""


def validate_strategy_source(code: str) -> ast.Module:
    """Parse source and validate the import and call restrictions."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise StrategyValidationError(f"Line {exc.lineno}: {exc.msg}") from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_IMPORT_ROOTS:
                    raise StrategyValidationError(
                        f"Line {node.lineno}: import '{alias.name}' is not in the allowed whitelist"
                    )
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root not in ALLOWED_IMPORT_ROOTS:
                raise StrategyValidationError(
                    f"Line {node.lineno}: import from '{node.module}' is not in the allowed whitelist"
                )
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in FORBIDDEN_CALLS:
                raise StrategyValidationError(
                    f"Line {node.lineno}: call to '{node.func.id}()' is not permitted"
                )
    return tree


def load_strategy_class(code: str) -> type[BaseGoldStrategy]:
    """Validate and dynamically load the BaseGoldStrategy subclass from source code."""
    validate_strategy_source(code)
    namespace: dict[str, Any] = {}
    exec(compile(code, "<aulab_strategy>", "exec"), namespace)
    for obj in namespace.values():
        if isinstance(obj, type) and issubclass(obj, BaseGoldStrategy) and obj is not BaseGoldStrategy:
            return obj
    raise StrategyValidationError("No subclass of BaseGoldStrategy found in source code")


def extract_strategy_meta(code: str) -> dict[str, Any]:
    """Read literal metadata and ParamSpec declarations without evaluating strategy code."""
    tree = validate_strategy_source(code)
    sdk_modules = {"aulab.sdk", "aulab.sdk.strategy"}
    sdk_names = {"BaseGoldStrategy": set(), "ParamSpec": set()}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module in sdk_modules:
            for alias in node.names:
                if alias.name in sdk_names:
                    sdk_names[alias.name].add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in sdk_modules:
                    for name, references in sdk_names.items():
                        references.add(f"{alias.asname or alias.name}.{name}")

    cls = next(
        (node for node in tree.body if isinstance(node, ast.ClassDef)
         and any(ast.unparse(base) in sdk_names["BaseGoldStrategy"] for base in node.bases)),
        None,
    )
    if cls is None:
        raise StrategyValidationError("No subclass of BaseGoldStrategy found in source code")

    fields = {
        "strategy_id": "strategy_id",
        "strategy_name": "name",
        "category": "category",
        "description": "description",
        "supported_instruments": "supported_instruments",
        "default_timeframe": "default_timeframe",
        "param_specs": "params",
    }
    meta: dict[str, Any] = {
        key: getattr(BaseGoldStrategy, attr) for attr, key in fields.items()
    }
    meta["supported_instruments"] = list(meta["supported_instruments"])
    meta["params"] = []
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign):
            targets, value = stmt.targets, stmt.value
        elif isinstance(stmt, ast.AnnAssign):
            targets, value = [stmt.target], stmt.value
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Pass)) or (
            isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ):
            continue
        else:
            raise StrategyValidationError(f"Line {stmt.lineno}: strategy class body must use declarations")

        for target in targets:
            if not isinstance(target, ast.Name) or target.id not in fields or value is None:
                continue
            try:
                if target.id == "param_specs":
                    if not isinstance(value, (ast.List, ast.Tuple)):
                        raise ValueError
                    specs = []
                    for item in value.elts:
                        if (isinstance(item, ast.Call) and ast.unparse(item.func) in sdk_names["ParamSpec"]
                            and not item.args and all(kw.arg is not None for kw in item.keywords)):
                            spec = {kw.arg: ast.literal_eval(kw.value) for kw in item.keywords}
                        else:
                            spec = ast.literal_eval(item)
                        specs.append(ParamSpec.model_validate(spec).model_dump())
                    meta["params"] = specs
                else:
                    literal = ast.literal_eval(value)
                    if target.id == "supported_instruments":
                        if not isinstance(literal, (list, tuple)) or any(
                            item not in INSTRUMENT_PRESETS for item in literal
                        ):
                            raise ValueError
                        literal = list(literal)
                    elif not isinstance(literal, str):
                        raise ValueError
                    meta[fields[target.id]] = literal
            except (TypeError, ValueError) as exc:
                raise StrategyValidationError(
                    f"Line {stmt.lineno}: invalid static declaration for {target.id}"
                ) from exc
    return meta


class GoldCommInfo(bt.CommInfoBase):
    """Backtrader commission and margin model tailored for gold futures and spot."""

    params = (
        ("stocklike", False),
        ("commtype", bt.CommInfoBase.COMM_FIXED),
        ("mult", 1.0),
        ("margin", 1.0),
        ("margin_mode", "rate"),
        ("margin_rate", 0.12),
        ("fixed_margin", 0.0),
        ("commission_mode", "per_lot"),
        ("commission_value", 0.0),
    )

    def get_margin(self, price: float) -> float:
        if self.p.margin_mode == "fixed_per_lot":
            return float(self.p.fixed_margin)
        return float(price) * float(self.p.mult) * float(self.p.margin_rate)

    def getvalue(self, position: bt.Position, price: float) -> float:
        """Return locked margin at entry price so Backtrader equity stays exact.

        Backtrader marks futures PnL directly into broker cash on every bar via
        `cashadjust()` and releases `abs(size) * get_margin(position.price)` on
        close. Using `position.price` here (paired with `shortcash=False`) prevents
        dynamic `rate`-mode margin changes from distorting equity and drawdown.
        """
        if not position.size:
            return 0.0
        return abs(float(position.size)) * self.get_margin(float(position.price))

    def _getcommission(self, size: float, price: float, pseudoexec: bool) -> float:
        if self.p.commission_mode == "per_lot":
            return abs(float(size)) * float(self.p.commission_value)
        return abs(float(size)) * float(price) * float(self.p.mult) * float(self.p.commission_value)


class GoldBroker(bt.brokers.BackBroker):
    """Record the slippage Backtrader actually applied to each execution."""

    def _try_exec(self, order: bt.Order) -> None:
        self._slippage_per_unit = 0.0
        size_before = order.executed.size
        super()._try_exec(order)
        filled = abs(order.executed.size - size_before)
        if filled:
            # Backtrader's notification clones share order.info with the original order.
            multiplier = self.getcommissioninfo(order.data).p.mult
            order.info["slippage_cost"] = order.info.get("slippage_cost", 0.0) + (
                self._slippage_per_unit * filled * multiplier
            )

    def _slip_up(self, pmax: float, price: float, doslip: bool = True, lim: bool = False) -> float | None:
        matched = super()._slip_up(pmax, price, doslip, lim)
        if matched is not None:
            self._slippage_per_unit = max(0.0, matched - price)
        return matched

    def _slip_down(self, pmin: float, price: float, doslip: bool = True, lim: bool = False) -> float | None:
        matched = super()._slip_down(pmin, price, doslip, lim)
        if matched is not None:
            self._slippage_per_unit = max(0.0, price - matched)
        return matched


def _compute_metrics(
    equity_points: list[tuple[Any, float, float]],
    trades: list[Any],
    executions: list[Any],
    cost: TradingCostModel,
    instrument: InstrumentCode,
    timeframe: str,
) -> tuple[PerformanceMetrics, list[EquityPoint]]:
    currency = INSTRUMENT_PRESETS[instrument].currency
    initial_capital = cost.initial_capital

    if not equity_points:
        metrics = PerformanceMetrics(
            currency=currency,
            initial_capital=initial_capital,
            final_equity=initial_capital,
            total_return_pct=0.0,
            annualized_return_pct=0.0,
            max_drawdown_abs=0.0,
            max_drawdown_pct=0.0,
            max_drawdown_duration_bars=0,
            total_trades=0,
            win_rate_pct=0.0,
            avg_bars_held=0.0,
            total_commission=0.0,
        )
        return metrics, []

    peak = initial_capital
    max_dd_abs = 0.0
    max_dd_pct = 0.0
    cur_dd_dur = 0
    max_dd_dur = 0
    curve: list[EquityPoint] = []

    for ts, eq, cash in equity_points:
        if eq >= peak:
            peak = eq
            cur_dd_dur = 0
        else:
            cur_dd_dur += 1
            max_dd_dur = max(max_dd_dur, cur_dd_dur)
        dd_abs = peak - eq
        dd_pct = (dd_abs / peak * 100.0) if peak > 0 else 0.0
        max_dd_abs = max(max_dd_abs, dd_abs)
        max_dd_pct = max(max_dd_pct, dd_pct)
        curve.append(
            EquityPoint(
                timestamp=ts,
                equity=round(eq, 2),
                cash=round(cash, 2),
                drawdown_pct=round(dd_pct, 4),
            )
        )

    final_eq = equity_points[-1][1]
    total_ret = (final_eq - initial_capital) / initial_capital

    first_ts, last_ts = equity_points[0][0], equity_points[-1][0]
    elapsed_days = max(1.0, (last_ts - first_ts).total_seconds() / 86400.0)
    if total_ret <= -1.0:
        ann_ret = -1.0
    else:
        # Cap log-annualized return at 1000x (100,000%/yr) to prevent overflow on 1-day runs.
        log_ann = math.log1p(total_ret) * (365.0 / elapsed_days)
        ann_ret = math.expm1(min(log_ann, math.log(1001.0))) if log_ann > -20.0 else -1.0

    # Trading-session daily equity returns for Sharpe / Sortino (never UTC midnight).
    eq_df = pd.DataFrame(
        {
            "timestamp": pd.to_datetime([pt[0] for pt in equity_points], utc=True),
            "equity": [float(pt[1]) for pt in equity_points],
        }
    )
    eq_with_td = add_trading_day_column(eq_df, instrument)
    daily_eq = eq_with_td.groupby("trading_day", sort=True)["equity"].last().dropna()
    if len(daily_eq) >= 2 and initial_capital > 0:
        first_day_ret = (float(daily_eq.iloc[0]) - initial_capital) / initial_capital
        subsequent_rets = daily_eq.pct_change().dropna()
        daily_rets = pd.concat(
            [pd.Series([first_day_ret], dtype=float), subsequent_rets.reset_index(drop=True)],
            ignore_index=True,
        )
    else:
        daily_rets = daily_eq.pct_change().dropna()

    sharpe: float | None = None
    sortino: float | None = None
    if len(daily_rets) >= 2:
        std = float(daily_rets.std(ddof=1))
        mean = float(daily_rets.mean())
        if std > 1e-12:
            sharpe = round((mean / std) * math.sqrt(252.0), 4)
        # Target downside deviation (MAR=0) divides by total observations N, not len(downside).
        if (daily_rets < 0).any():
            downside_sq = np.square(np.minimum(daily_rets.to_numpy(dtype=float), 0.0))
            d_std = float(np.sqrt(np.mean(downside_sq)))
            if d_std > 1e-12:
                sortino = round((mean / d_std) * math.sqrt(252.0), 4)

    calmar = round((ann_ret * 100.0) / max_dd_pct, 4) if max_dd_pct > 1e-9 else None

    total_trades = len(trades)
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl < 0]
    win_rate = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
    gross_win = sum(t.net_pnl for t in wins)
    gross_loss = abs(sum(t.net_pnl for t in losses))
    profit_factor = round(gross_win / gross_loss, 4) if gross_loss > 1e-9 else None
    avg_bars = (sum(t.bars_held for t in trades) / total_trades) if total_trades > 0 else 0.0
    total_comm = sum(ex.commission for ex in executions)
    realized_pnl = sum(t.net_pnl for t in trades)
    unrealized_pnl = (final_eq - initial_capital) - realized_pnl

    metrics = PerformanceMetrics(
        currency=currency,
        initial_capital=round(initial_capital, 2),
        final_equity=round(final_eq, 2),
        total_return_pct=round(total_ret * 100.0, 4),
        annualized_return_pct=round(ann_ret * 100.0, 4),
        max_drawdown_abs=round(max_dd_abs, 2),
        max_drawdown_pct=round(max_dd_pct, 4),
        max_drawdown_duration_bars=max_dd_dur,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        calmar_ratio=calmar,
        total_trades=total_trades,
        win_rate_pct=round(win_rate, 2),
        profit_factor=profit_factor,
        avg_bars_held=round(avg_bars, 2),
        total_commission=round(total_comm, 4),
        realized_pnl=round(realized_pnl, 2),
        unrealized_pnl=round(unrealized_pnl, 2),
    )
    return metrics, curve


def run_backtest_from_df(
    bars_df: pd.DataFrame,
    strategy_cls: type[BaseGoldStrategy],
    instrument: InstrumentCode,
    timeframe: str,
    cost: TradingCostModel,
    user_params: dict[str, Any] | None = None,
    rollovers: list[RolloverEvent] | None = None,
    close_on_end: bool = False,
    trade_start_time: datetime | None = None,
    signal_events_out: list[dict[str, Any]] | None = None,
) -> tuple[BacktestResult, list[dict[str, float | int]], list[str]]:
    """Run a Backtrader simulation on prepared UTC bars (Next-Bar Open execution)."""
    if bars_df.empty:
        raise ValueError("No bars available in the requested time range")

    ordered = bars_df.sort_values("timestamp").copy()
    bt_df = ordered[["timestamp", "open", "high", "low", "close", "volume"]].copy()
    bt_df["datetime"] = pd.to_datetime(bt_df["timestamp"], utc=True).dt.tz_localize(None)
    bt_df = bt_df.set_index("datetime")[["open", "high", "low", "close", "volume"]]

    cerebro = bt.Cerebro(stdstats=False)
    cerebro.setbroker(GoldBroker())
    cerebro.broker.setcash(cost.initial_capital)
    # Use `GoldCommInfo.getvalue(position, price)` so dynamic margin never distorts open-bar equity.
    cerebro.broker.set_shortcash(False)
    # Next-Bar Open execution (no cheat-on-open / cheat-on-close look-ahead).
    cerebro.broker.set_coc(False)
    cerebro.broker.set_coo(False)

    if cost.slippage_value > 0:
        if cost.slippage_mode == "price_tick":
            tick = INSTRUMENT_PRESETS[instrument].price_tick
            cerebro.broker.set_slippage_fixed(
                fixed=cost.slippage_value * tick, slip_open=True, slip_match=True
            )
        else:
            cerebro.broker.set_slippage_perc(
                perc=cost.slippage_value / 10000.0, slip_open=True, slip_match=True
            )

    comm_info = GoldCommInfo(
        mult=cost.contract_size,
        margin_mode=cost.margin_mode,
        margin_rate=cost.margin_rate,
        fixed_margin=cost.fixed_margin,
        commission_mode=cost.commission_mode,
        commission_value=cost.commission_value,
    )
    cerebro.broker.addcommissioninfo(comm_info)

    data_feed = bt.feeds.PandasData(dataname=bt_df, openinterest=None)
    cerebro.adddata(data_feed, name=instrument)
    cerebro.addstrategy(
        strategy_cls,
        instrument=instrument,
        timeframe=timeframe,
        contract_size=cost.contract_size,
        margin_mode=cost.margin_mode,
        margin_rate=cost.margin_rate,
        fixed_margin=cost.fixed_margin,
        close_on_end=close_on_end,
        total_bars=len(bt_df),
        trade_start_ts=trade_start_time.isoformat() if trade_start_time is not None else None,
        user_params=user_params or {},
    )

    strat: BaseGoldStrategy = cerebro.run(runonce=False)[0]
    if signal_events_out is not None:
        signal_events_out.extend(strat.signal_events)
    metrics, curve = _compute_metrics(
        strat.equity_points,
        strat.trades,
        strat.executions,
        cost,
        instrument,
        timeframe,
    )

    if trade_start_time is not None:
        ts_utc = pd.to_datetime(ordered["timestamp"], utc=True)
        cutoff = pd.Timestamp(trade_start_time)
        cutoff_utc = cutoff.tz_localize("UTC") if cutoff.tzinfo is None else cutoff.tz_convert("UTC")
        bar_rows = ordered[ts_utc >= cutoff_utc]
        if bar_rows.empty:
            bar_rows = ordered
    else:
        bar_rows = ordered

    compact_bars = [
        {
            "time": int(ts.timestamp()),
            "open": round(float(open_px), 4),
            "high": round(float(high_px), 4),
            "low": round(float(low_px), 4),
            "close": round(float(close_px), 4),
            "volume": round(float(vol), 4),
        }
        for ts, open_px, high_px, low_px, close_px, vol in zip(
            bar_rows["timestamp"],
            bar_rows["open"],
            bar_rows["high"],
            bar_rows["low"],
            bar_rows["close"],
            bar_rows["volume"],
            strict=True,
        )
    ]

    result = BacktestResult(
        metrics=metrics,
        equity_curve=curve,
        executions=strat.executions,
        trades=strat.trades,
        rollovers=rollovers or [],
        bars_count=len(compact_bars),
    )
    return result, compact_bars, strat.logs
